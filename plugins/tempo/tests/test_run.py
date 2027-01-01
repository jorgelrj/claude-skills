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
import shlex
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

os.environ.pop("TEMPO_SLOT", None)  # set when these tests run under a heavy run: the runs they start would take no slot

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


def until_there(path, folder):
    """Shell text that waits for the file `path`. It ends by itself when the test's folder is gone, and after 5 minutes: a
    test that was killed leaves no loop behind (#401)."""
    return f"i=0; while [ ! -e {path} ] && [ -d {folder} ] && [ $i -lt 3000 ]; do i=$((i+1)); sleep 0.1; done"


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
        always, never, flag = ("heavy", "heavy"), (None, None), (None, "heavy")  # the result without and with --heavy
        check = ("check", "check")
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
                (POD, POD["commands"]["lint"], check),
                (POD, POD["commands"]["build"], always),
                (POD, f"{APP} && flutter build web", always),
                (NPM, "npm test", always),
                (NPM, 'export CI="1"; npm test', always),
                (NPM, "npx jest a.test.ts", flag),
                (NPM, "npm run lint", check),
                ({}, "npm test", flag)):
            got = tuple(tempo_run.decide_pool([cmd], f, cfg) for f in (False, True))
            self.assertEqual(got, want, cmd)
        self.assertIsNone(tempo_run.decide_pool(["python3", "/x/tempo_integrate.py", "d", "--extra", "cd a && npm test"], True, NPM))
        self.assertEqual(tempo_run.decide_pool(["npm", "test"], False, NPM), "heavy")  # an argument list, not a shell line
        self.assertEqual(tempo_run.decide_pool(["flutter", "test", "-j", "4"], False, POD), "heavy")
        local = {"commands": {"test_one": "pytest {tests}", "test_local": "pytest -m 'not ci' {tests}"}}
        self.assertEqual([tempo_run.decide_pool([c], False, local) for c in (
            "pytest", "pytest tests/", "pytest tests/test_a.py::test_b", "pytest -m 'not ci'", "pytest -m 'not ci' tests/test_a.py")],
            ["heavy", "heavy", None, "heavy", None])

    def test_typecheck_lint_and_build_queue_without_a_config(self):
        for cmd in ("tsc --noEmit", "cd web && npx tsc -b", "node --max-old-space-size=6144 node_modules/.bin/tsc -p .",
                    "pnpm typecheck", "pnpm --filter web typecheck:server", "pnpm -r lint", "yarn workspace web lint:ci",
                    "CI=1 timeout 600 corepack pnpm lint", "npm test; npm run lint", "flutter analyze", "fvm dart analyze lib",
                    "melos run analyze", "melos exec -- flutter analyze", "make lint", "turbo run lint test", "cargo clippy",
                    "bash -c 'tsc -b'", "true | eslint .", "echo a\nknip", "node_modules/.bin/tsc.cmd"):
            self.assertEqual(tempo_run.decide_pool([cmd], False, {}), "check", cmd)
        for cmd in ("npm run build", "next build", "flutter build apk", "gradle build", "./gradlew assembleDebug", "mvn -q verify",
                    "cargo build", "make build", "nx run web:build", "turbo run lint build", "tsc -b && npm run build:prod"):
            self.assertEqual(tempo_run.decide_pool([cmd], False, {}), "heavy", cmd)
        for cmd in ("grep -rn eslint src", 'grep -E "eslint|tsc" x', "flutter test test/lint_test.dart", "git commit -m 'run tsc && lint'",
                    "echo ok # && tsc", "tsc --version", "tsc --watch", "vite build -w", "npm run build:watch", "npm install eslint",
                    "cat tsc.txt > eslint", "pnpm -w install"):
            self.assertIsNone(tempo_run.decide_pool([cmd], False, {}), cmd)

    def test_a_shell_script_is_read(self):
        (self.tmp / "app").mkdir()
        (self.tmp / "app" / "check.sh").write_text("#!/bin/sh\nset -e\n# eslint comes later\nvitest run a.test.ts\ntsc --noEmit 2>&1 | tail\n")
        (self.tmp / "suite.sh").write_text("npm test\nnpm run lint\n")
        (self.tmp / "self.sh").write_text("sh self.sh\n")
        pool = lambda cmd, cfg=NPM: tempo_run.decide_pool([cmd], False, cfg, str(self.tmp))
        self.assertEqual([pool(c, {}) for c in ("sh app/check.sh", "bash -e app/check.sh", "cd app && ./check.sh", "source app/check.sh")], ["check"] * 4)
        self.assertEqual([pool("sh suite.sh"), pool("sh self.sh"), pool("sh missing.sh")], ["heavy", None, None])

    def test_which_config_command_wins(self):
        cfg = {"commands": {"test_one": "pytest {tests}", "typecheck": "make types", "lint_scoped": "cd {package} && ./lint.sh",
                            "build": "cd {package} && npm run build", "build_scoped": "cd {package} && npm run build"}}
        pool = lambda cmd, flag=True: tempo_run.decide_pool([cmd], flag, cfg, str(self.tmp))
        self.assertEqual([pool("make types"), pool("cd a && ./lint.sh"), pool("cd a && npm run build", False)], ["check", "check", "heavy"])
        self.assertEqual([pool("./big && make types"), pool("pytest a_test.py"), pool("pytest a_test.py && make types")], ["heavy", None, "heavy"])
        self.assertEqual(pool("pytest a_test.py && make types", False), "check")
        self.assertEqual(tempo_run.decide_pool(["python3", "/x/tempo_branches.py", "fold", "d", "--check", "tsc"], False, {}), "check")
        self.assertIsNone(tempo_run.decide_pool(["python3 /x/tempo_branches.py fold d"], True, {}))

    def test_workspace_flags_launchers_and_shell_options(self):
        pool = lambda cmd: tempo_run.decide_pool([cmd], False, {}, str(self.tmp))
        for cmd in ("npm run typecheck -w app", "npm run lint -w packages/a", "npm -w web run lint", "pnpm -r --parallel run typecheck",
                    "npm exec tsc -- --noEmit", "npm exec -- tsc", "npx --no-install tsc", "bash -o pipefail -c 'npm run lint'"):
            self.assertEqual(pool(cmd), "check", cmd)
        for cmd in ("npm run build -w web", "npm run build -w=web", "pnpm build -w", "npm run -w web build", "pnpm run -r build",
                    "npm --workspace=web run build", "bun run --filter web build", "pnpm turbo build", "yarn turbo run build",
                    "pnpm next build", "pnpm vite build", "pnpm nx run-many -t build", "timeout -k 5 600 npm run build",
                    "env -u FOO npm run build", "env -i time -p npm run build", "bash -euo pipefail -c 'npm run build'"):
            self.assertEqual(pool(cmd), "heavy", cmd)
        for cmd in ("tsc -w", "pnpm tsc -w", "pnpm vite build -w", "pnpm -w add eslint"):
            self.assertIsNone(pool(cmd), cmd)

    def test_a_heredoc_body_is_not_read_as_commands(self):
        pool = lambda cmd: tempo_run.decide_pool([cmd], False, {}, str(self.tmp))
        (self.tmp / "all.sh").write_text("set -e\ncat > n.txt <<EOF\nit's generated\nEOF\nnpm run build\n")
        for cmd in ("bash all.sh", "cat <<EOF\ndon't\nEOF\nnpm run build", "cat <<-'END' > x\n\tit's\n\tEND\nnpm run build",
                    "bash <<EOF\nnpm run build\nEOF", "grep '<<' x\nnpm run build"):
            self.assertEqual(pool(cmd), "heavy", cmd)
        self.assertIsNone(pool("cat > x.sh <<EOF\nnpm run build\nEOF"))

    def test_a_script_as_a_config_command(self):
        (self.tmp / "scripts").mkdir()
        (self.tmp / "scripts" / "test.sh").write_text("flutter test\n")
        (self.tmp / "scripts" / "lint.sh").write_text("custom-linter .\n")
        cfg = {"commands": {"test": "./scripts/test.sh", "lint": "bash scripts/lint.sh"}}
        pool = lambda cmd, flag=False: tempo_run.decide_pool([cmd], flag, cfg, str(self.tmp))
        self.assertEqual([pool("./scripts/test.sh"), pool("bash scripts/lint.sh"), pool("bash scripts/lint.sh", True)],
                         ["heavy", "check", "check"])

    def test_review_leftovers(self):
        pool = lambda cmd, cfg={}: tempo_run.decide_pool([cmd], False, cfg, str(self.tmp))
        for cmd in ("npm run build -w web --watch", "npm run build -w app -- --watch", "npm run build -- -w",
                    "npm run lint -w app --help"):
            self.assertIsNone(pool(cmd), cmd)
        for cmd in ("/bin/bash <<EOF\nnpm run build\nEOF", "pnpm --filter web exec vite build", "pnpm --filter web vite build",
                    "yarn workspaces foreach -A run build", """git commit -m "$(cat <<'EOF'\nuse 6" pipe\nEOF\n)" && npm run build""",
                    "echo $'it\\'s' && npm run build", 'echo "never closed\nnpm run build'):
            self.assertEqual(pool(cmd), "heavy", cmd)
        for cmd in ("pnpm -r exec tsc --noEmit", "pnpm --filter web exec tsc --noEmit", "pnpm -r exec eslint .", "npm exec -w web -- tsc"):
            self.assertEqual(pool(cmd), "check", cmd)
        (self.tmp / "scripts").mkdir()
        (self.tmp / "scripts" / "test.sh").write_text("flutter test\n")
        self.assertEqual(pool("bash scripts/test.sh", {"commands": {"test": "./scripts/test.sh"}}), "heavy")
        (self.tmp / "big.sh").write_text('node -e "\n' + "const value = 'some text';\n" * 2000 + '"\nnpm run build\n')
        start = time.monotonic()
        self.assertEqual(pool("bash big.sh"), "heavy")  # one pass over a long quoted argument
        self.assertLess(time.monotonic() - start, 5)

    def test_heavy_slots_leave_cpus_free(self):
        for n, want in ((2, 1), (8, 1), (12, 2), (24, 4)):
            with mock.patch.object(tempo_run.os, "cpu_count", return_value=n):
                self.assertEqual(tempo_run.default_slots(env={}), want, n)
        self.assertEqual(tempo_run.default_slots({"heavy_slots": 3}, {}), 3)

    @unittest.skipIf(sys.platform == "win32", "no nice value there")
    def test_a_heavy_run_has_a_lower_priority_and_a_scoped_one_does_not(self):
        show = [sys.executable, "-c", "import os; print('NICE', os.nice(0))"]
        was, d = os.nice(0), self.task("version: 1\n")
        nice = lambda *flags: int(self.run_py(SCRIPTS / "tempo_run.py", *flags, "--", *show).stdout.split("NICE ")[-1].split()[0])
        self.assertEqual(nice(), was)
        self.assertEqual(nice("--heavy"), min(was + 10, 19))
        (d.parent / "config.yaml").write_text("version: 1\nlimits:\n  heavy_nice: 0\n")
        self.assertEqual(nice("--heavy", "--task", d, "--in", self.tmp / "repo"), was)

    def test_check_slots_count_memory(self):
        with mock.patch.object(tempo_run.os, "cpu_count", return_value=12):
            for mb, want in ((16384, 1), (36864, 3), (131072, 3), (4096, 1), (None, 3)):
                with mock.patch.object(tempo_run, "total_mb", return_value=mb):
                    self.assertEqual(tempo_run.check_slots(env={}), want, mb)
        self.assertEqual(tempo_run.check_slots({"check_slots": 5}, {}), 5)
        self.assertEqual(tempo_run.check_slots({"check_slots": 5}, {"TEMPO_CHECK_SLOTS": "2"}), 2)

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
        run = self.start(name, f"touch {up}; {until_there(self.tmp / 'go', self.tmp)}", **env)
        self.until(up.exists)
        return run

    def states(self):
        return [p.read_text(encoding="utf-8") for p in self.tmp.glob("tempo-run-*/state")]

    def waiting(self, holder):
        self.until(lambda: any(s.startswith("waiting for a slot: " + holder) for s in self.states()))

    def tool(self, name):
        """A stand-in for a checker: `<name> UP GO` touches UP and stays until GO is there."""
        (self.tmp / "bin").mkdir(exist_ok=True)
        (self.tmp / "bin" / name).write_text('#!/bin/sh\ntouch "$1"\n' + until_there('"$2"', f"'{self.tmp}'") + "\n")
        (self.tmp / "bin" / name).chmod(0o755)
        return str(self.tmp / "bin")

    @unittest.skipIf(sys.platform == "win32", "PATH is split differently there")
    def test_checks_queue_in_a_pool_of_their_own(self):
        path = self.tool("eslint") + os.pathsep + os.environ["PATH"]

        def check(label):
            out = tempfile.TemporaryFile("w+", dir=self.tmp)
            proc = subprocess.Popen([sys.executable, str(SCRIPTS / "tempo_run.py"), "--label", label, "--max", "0", "--",
                                     f"eslint {self.tmp}/up-{label} {self.tmp}/go-{label}"], cwd=self.tmp, stdout=out, stderr=out,
                                    env={**self.env, "PATH": path, "TEMPO_CHECK_SLOTS": "1"}, stdin=subprocess.DEVNULL)
            self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(), out.close()))
            return proc

        first = check("a")
        self.until((self.tmp / "up-a").exists)
        second = check("b")
        self.waiting("a")
        self.assertFalse((self.tmp / "up-b").exists())
        heavy, said = self.start("suite", "echo ran")  # a full check pool holds no heavy run up
        self.assertEqual(heavy.wait(timeout=60), 0, said())
        (self.tmp / "go-a").touch()
        self.until((self.tmp / "up-b").exists)
        (self.tmp / "go-b").touch()
        self.assertEqual([first.wait(timeout=60), second.wait(timeout=60)], [0, 0])

    def test_a_command_known_to_be_short_does_not_wait_for_the_suite(self):
        d = self.task("version: 1\nlimits:\n  heavy_slots: 1\n")
        subprocess.run(["git", "-C", str(self.tmp / "repo"), "-c", "user.name=t", "-c", "user.email=t@example.test", "-c",
                        "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        call = lambda *more: self.run_py(SCRIPTS / "tempo_run.py", "--heavy", "--again", "--task", d, "--in", self.tmp / "repo", *more, "--", "echo quick")
        self.assertIn("EXIT: 0", call().stdout)  # its first run: the length is learned
        first, _ = self.holding()
        again = call("--max", "40")
        self.assertIn("EXIT: 0", again.stdout)
        self.assertIsNone(first.poll())
        self.assertEqual([e["quick"] for e in self.events(d, "run")], [False, True])
        (d.parent / "config.yaml").write_text("version: 1\nlimits:\n  heavy_slots: 1\n  quick_slots: 0\n")
        self.assertIn("RUNNING", call("--max", "3").stdout)
        (self.tmp / "go").touch()
        first.wait(timeout=60)

    def test_a_run_started_under_a_slot_takes_none(self):
        inner = shlex.join([sys.executable, str(SCRIPTS / "tempo_run.py"), "--heavy", "--slots", "1", "--max", "0", "--",
                            f"touch {self.tmp}/inner"])
        run, said = self.start("outer", inner)
        self.assertEqual(run.wait(timeout=60), 0, said())
        self.assertTrue((self.tmp / "inner").exists())

    def test_under_a_slot_a_run_still_queued_is_not_joined(self):
        d = self.task()
        run = self.tmp / "tempo-run-queued"
        run.mkdir()
        key = {"line": "x", "top": str(self.tmp)}
        (run / "opts.json").write_text(json.dumps({"head": "abc", "clean": True, "key": key, "pid": os.getpid()}))
        tempo_state.add_event(d, ev="run", dir=str(run))
        self.assertEqual(tempo_run.twin(d, key, "abc", "commit"), (run, True))
        with mock.patch.dict(os.environ, {"TEMPO_SLOT": "1"}):
            self.assertIsNone(tempo_run.twin(d, key, "abc", "commit"))
            (run / "command").write_text("1 0")
            self.assertEqual(tempo_run.twin(d, key, "abc", "commit"), (run, True))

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
    """A heavy run or a check waits for room before it takes its slot, up to a cap."""

    class Clock:
        def __init__(self, at=()):
            self.t, self.at = 0.0, list(at)  # at: (time, what happens then)

        def now(self):
            return self.t

        def sleep(self, s):
            self.t += s
            while self.at and self.at[0][0] <= self.t:
                self.at.pop(0)[1]()

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"TEMPO_CACHE": self.env["TEMPO_CACHE"], "TEMPO_OWNER": "0",
                                           "TEMPO_LOCK_DIR": str(self.tmp / "locks")})
        env.start()
        self.addCleanup(env.stop)

    def hold(self, name):
        held = tempo_state.lease(name, wait=0)
        self.assertTrue(held.__enter__(), name)
        return lambda: held.__exit__(None, None, None)

    def wait(self, loads, room, free=None, pool="heavy", at=()):
        """take_slot on a faked machine and clock: (what it returned, the state lines, was a slot held while waiting)."""
        c, seen, held = self.Clock(at), [], []

        def on_room(why):
            seen.append(why)
            held.append(bool(tempo_state.leased(f"{pool}:0")))
        with mock.patch.object(tempo_run, "load1", side_effect=list(loads) + [loads[-1]] * 10000), \
                mock.patch.object(tempo_run, "cpus", return_value=10), \
                mock.patch.object(tempo_run, "free_mb", return_value=free):
            slot, gate, waited, _, load_wait, why, capped = tempo_run.take_slot(pool, 1, "x", room, None, on_room, c.now, c.sleep)
        kept = bool(gate)
        for lease in (slot, gate):
            lease and tempo_run.release(lease)
        return (waited, load_wait, why, capped, kept), seen, any(held)

    def test_it_waits_without_a_slot_and_starts_when_the_load_drops(self):
        out, seen, held = self.wait([20.0, 16.0, 9.0], {"max_load": 1.5, "wait_minutes": 20})
        self.assertEqual(out, (0, 2 * tempo_run.POLL, "load 16.0 / 10 CPUs", False, True))  # waited: it keeps `admit`
        self.assertEqual(seen, ["load 20.0 / 10 CPUs", "load 16.0 / 10 CPUs"])  # the STATE line while it waits
        self.assertFalse(held)
        self.assertEqual(self.wait([1.0], {"max_load": 1.5})[0], (0, 0, None, False, False))

    def test_memory_holds_it_too_and_zero_turns_each_check_off(self):
        out, _, _ = self.wait([1.0], {"max_load": 1.5, "min_free_mb": 2048, "wait_minutes": 1}, free=900)
        self.assertEqual(out, (0, 60, "memory 900 MB free, under 2048", True, False))
        for room in ({"max_load": 0, "min_free_mb": 0, "wait_minutes": 20}, {"max_load": 0}):
            done = self.hold("admit")  # nothing to look at: no turn to wait for
            self.assertEqual(self.wait([99.0], room, free=1)[:2], ((0, 0, None, False, False), []))
            done()
        with mock.patch.object(tempo_run, "load1", return_value=None):  # Windows: no load average, slots only
            self.assertIsNone(tempo_run.busy({"max_load": 0.1}))

    def test_one_waiter_passes_at_a_time_and_the_cap_still_holds(self):
        done = self.hold("admit")
        out, seen, _ = self.wait([1.0], {"max_load": 1.5, "wait_minutes": 20}, pool="check", at=[(10, done)])
        self.assertEqual((out[1], seen[0], len(seen)), (10, "another run is starting", 2))
        done = self.hold("admit")  # kept: a lease nothing refers to is given back
        self.assertEqual(self.wait([99.0], {"max_load": 1.5, "wait_minutes": 1})[0][1:4], (60, "another run is starting", True))
        done()

    def test_a_full_pool_stops_the_cap_clock_and_never_keeps_the_gate(self):
        gates, taken = [], []
        fill = lambda: taken.append(self.hold("heavy:0"))
        look = lambda: gates.append(bool(tempo_state.leased("admit")))
        out, _, _ = self.wait([99.0], {"max_load": 1.5, "wait_minutes": 1}, at=[(30, fill), (40, look), (500, lambda: taken[0]())])
        self.assertEqual(gates, [False])
        self.assertEqual((out[1], out[3]), (60, True))  # 30 s before the pool filled, 30 s after
        self.assertGreater(out[0], 400)

    def test_a_quick_slot_is_free_while_the_heavy_ones_are_taken(self):
        room, done = {"max_load": 0}, self.hold("heavy:0")
        slot, *_, = tempo_run.take_slot("heavy", 1, "x", room, quick=1)
        self.assertTrue(tempo_state.leased("heavy:quick-0"))
        tempo_run.release(slot)
        c = self.Clock([(10, done)])
        slot, _, waited, *_ = tempo_run.take_slot("heavy", 1, "x", room, clock=c.now, sleep=c.sleep)  # not known to be short
        self.assertEqual(waited, 10)
        tempo_run.release(slot)

    def test_the_last_length_of_a_command_is_known_in_every_worktree(self):
        at = lambda top, line="make build": tempo_run.length_key("/r/.git", {"line": f"cd {top} && {line}", "top": top, "at": "."})
        here, there = at("/r"), at("/r/.tempo/worktrees/a")
        self.assertEqual(here, there)
        self.assertNotEqual(here, at("/r", "make test"))
        self.assertIsNone(tempo_run.length_key(None, {"line": "x", "top": None}))
        self.assertFalse(tempo_run.known_short(None))
        for code, seconds, want in ((1, 3, False), (0, 20, True), (1, 3, True), (1, 90, False), (0, 59, True), (0, 61, False)):
            tempo_run.remember_length(here, code, seconds)
            self.assertEqual(tempo_run.known_short(there), want, (code, seconds))
        with mock.patch.object(tempo_run, "LENGTHS", 2), mock.patch.object(tempo_run.time, "time", side_effect=(10 ** 10 + i for i in range(99))):
            for name in "abc":
                tempo_run.remember_length((here[0], name), 0, 5)
        self.assertEqual(sorted(tempo_state.record("claims", here[0])), ["b", "c"])
        with mock.patch.object(tempo_state, "record", side_effect=tempo_state.StoreError("x")), \
                mock.patch.object(tempo_state, "change_record", side_effect=tempo_state.StoreError("x")):
            tempo_run.remember_length(here, 0, 5)  # neither fails a run
            self.assertFalse(tempo_run.known_short(here))

    def test_admit_and_check_leases_are_machine_wide(self):
        for name in ("admit", "check:0"):
            done = self.hold(name)
            self.assertTrue(tempo_state.leased(name))
            done()
        self.assertTrue((self.tmp / "locks" / "tempo.db").is_file())

    def test_a_run_that_waited_keeps_the_next_back_while_it_starts(self):
        d, run = self.task(), self.tmp / "tempo-run-made"
        run.mkdir()
        look = shlex.join([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import tempo_state; "
                           "print('gate', bool(tempo_state.leased('admit')), bool(tempo_state.leased('heavy:0')))"])
        opts = {"label": "suite", "log": str(run / "out.log"), "heavy": True, "pool": "heavy", "slots": 1, "tail": 5,
                "timeout": None, "cmd": [f"{look}; sleep 6; {look}"], "cwd": str(self.tmp), "started": 0, "task": str(d),
                "room": {"max_load": 1.5}}
        with mock.patch.object(tempo_run, "POLL", 1.1), mock.patch.object(tempo_run, "SETTLE", 4), \
                mock.patch.object(tempo_run, "cpus", return_value=10), \
                mock.patch.object(tempo_run, "load1", side_effect=[20.0] + [1.0] * 100), \
                mock.patch.object(tempo_run, "reap_leftovers", return_value=([], [])):
            tempo_run.worker(run, opts, opts["cmd"])
        out = (run / "result.txt").read_text()
        self.assertIn("gate True True\ngate False True", out)
        self.assertIn("WAITED FOR: load 20.0 / 10 CPUs", out)

class Summary(Base):
    def run_in(self, cwd, cmd, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / "tempo_run.py"), *map(str, args), "--", cmd], capture_output=True,
                              text=True, env=self.env, cwd=cwd)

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

    def test_start_ticks_keeps_the_table_s_microsecond_precision(self):
        table_start = 638000000000000120  # CreationDate ticks: a whole number of microseconds
        filetime = table_start + 7 - 504911232000000000  # GetProcessTimes: 100 ns, 7 past it
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.tempo_os, "_created", return_value=filetime), \
                mock.patch.object(tempo_run.tempo_os, "ctypes", mock.Mock(), create=True):
            self.assertEqual(tempo_run.tempo_os.start_ticks(mock.Mock(_handle=5)), table_start)

class Stop(Base):
    @unittest.skipIf(sys.platform == "win32", "uses pgrep; check 6 of the Windows handoff covers stop there")
    def test_stop_ends_only_its_own_run(self):
        mark = f"sleep 3{os.getpid() % 1000:03d}"  # a command line no other test or task uses
        d = self.task()
        runs = []
        for _ in range(2):
            r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--max", "1", "--again", "--", mark)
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
        self.assertEqual(self.run_py(SCRIPTS / "tempo_run.py", "wait", runs[1], "--max", "1").returncode, 0)  # still running is an answer
        self.assertIn("already ended", self.run_py(SCRIPTS / "tempo_run.py", "stop", runs[0]).stdout)
        self.assertEqual(self.run_py(SCRIPTS / "tempo_run.py", "stop", self.tmp / "nope").returncode, 2)


class SameRun(Base):
    """#357: a run whose shell died is joined, or its pass is reused, on the same clean commit only."""

    def setUp(self):
        super().setUp()
        self.d = self.task("version: 1\ncommands:\n  test_one: 'sh t.sh {pattern}'\n  lint: 'sh t.sh lint'\n")
        self.repo, self.log = self.d.parents[1], self.tmp / "ran.txt"
        for k in ("AUTHOR", "COMMITTER"):
            self.env.update({f"GIT_{k}_NAME": "t", f"GIT_{k}_EMAIL": "t@example.test"})
        (self.repo / "t.sh").write_text(f"echo x >> '{self.log.as_posix()}'\ntest \"$1\" != bad\n")
        (self.repo / ".git/info/exclude").write_text(".tempo/\n")
        self.commit()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, env=self.env)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")

    def call(self, cmd, *args, where=None):
        """The first word of the answer, and how often the script has really run."""
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", self.d, "--in", where or self.repo, *args, "--", cmd)
        return r.stdout.split(":")[0], len(self.log.read_text().split()), r

    def test_a_pass_is_reused_on_the_same_commit_only(self):
        test, lint = "sh t.sh a_test.py", "sh t.sh lint"
        self.assertEqual(self.call(test)[:2], ("RUN", 1))
        word, n, r = self.call(test)
        self.assertEqual((word, n, r.returncode), ("REUSED", 1, 0))
        self.assertIn("RUN: sh t.sh a_test.py  EXIT: 0", r.stdout)
        self.assertEqual(self.call(test, "--again")[1], 2)
        self.assertEqual(self.call(lint)[1], 3)
        other = self.tmp / "T-001-wo-01"
        self.git("worktree", "add", "-q", "--detach", str(other))
        self.assertEqual(self.call(test, where=other)[:2], ("REUSED", 3))  # a builder's pass counts for the integrate
        self.assertEqual(self.call(lint, where=other)[:2], ("RUN", 4))  # a check may leave what a later step reads
        self.assertEqual(self.call("sh t.sh bad")[1] + 1, self.call("sh t.sh bad")[1])  # a failure is never reused
        (self.repo / "new.txt").write_text("x")
        self.assertEqual(self.call(test)[0], "RUN")
        self.commit()
        self.assertEqual(self.call(test)[0], "RUN")

    def test_a_pass_of_another_setup_or_a_changed_tree_is_not_reused(self):
        test = "sh t.sh a_test.py"
        self.call(test)
        self.env.update(API="staging", TERM_SESSION_ID="other")
        self.assertEqual(self.call(test)[:2], ("RUN", 2))
        self.env["TERM_SESSION_ID"] = "third"
        self.assertEqual(self.call(test)[:2], ("REUSED", 2))
        script = (self.repo / "t.sh").read_text()
        (self.repo / "t.sh").write_text(script + "echo '# x' >> t.sh; git checkout -q t.sh\n")  # an edit, put back before the end
        self.commit()
        self.assertEqual([self.call(test)[:2] for _ in (1, 2)], [("RUN", 3), ("RUN", 4)])
        (self.repo / "t.sh").write_text(script + "echo x > left.txt\n")
        self.commit()
        self.assertRegex(self.call(test)[2].stdout, r"TREE: \w+ dirty")
        (self.repo / "left.txt").unlink()
        self.git("config", "status.showUntrackedFiles", "no")
        (self.repo / "t.sh").write_text(script)
        self.commit()
        self.call(test)
        (self.repo / "new.txt").write_text("x")
        self.assertEqual(self.call(test)[0], "RUN")

    def test_a_run_started_by_another_run_reuses_the_pass(self):
        """The integrate goes through tempo_run.py itself, which exports the config's env and puts tool folders on PATH."""
        config = self.d.parent / "config.yaml"
        config.write_text(config.read_text() + "env:\n  API: local\n")
        (self.repo / ".git/info/exclude").write_text(".tempo/\nnode_modules/\n")
        (self.repo / "node_modules" / ".bin").mkdir(parents=True)
        self.env["EMPTY"] = ""
        self.assertEqual(self.call("sh t.sh a_test.py")[:2], ("RUN", 1))
        inner = [sys.executable, SCRIPTS / "tempo_run.py", "--task", self.d, "--in", self.repo, "--", "sh t.sh a_test.py"]
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", self.d, "--in", self.repo, "--", *inner)
        self.assertIn("REUSED: ", r.stdout)

    def test_a_run_that_still_goes_is_joined(self):
        (self.repo / "t.sh").write_text(f"echo x >> '{self.log.as_posix()}'\n" + until_there(f"'{(self.tmp / 'go').as_posix()}'", f"'{self.tmp.as_posix()}'") + "\n")
        self.commit()
        _, _, first = self.call("sh t.sh a_test.py", "--max", "1")
        run = first.stdout.split("ID: ")[1].split("  ")[0]
        self.addCleanup(self.run_py, SCRIPTS / "tempo_run.py", "stop", run)
        word, n, again = self.call("sh t.sh a_test.py", "--max", "1")
        self.assertEqual((word, n, again.returncode), ("JOINED", 1, 75))
        self.assertIn(f"ID: {run}", again.stdout)
        w = self.run_py(SCRIPTS / "tempo_run.py", "wait", run, "--max", "1")
        self.assertEqual((w.returncode, w.stdout.startswith("RUNNING (no result yet): ")), (0, True), w.stdout)
        (self.tmp / "go").touch()
        self.assertEqual(self.call("sh t.sh a_test.py")[1:2], (1,))

    def test_a_run_that_ends_while_it_is_looked_at_is_reused(self):
        """#403: the run ended after the look for its result and before the look at its process, so it ran twice."""
        run = self.tmp / "tempo-run-ending"
        run.mkdir()
        key, up = {"line": "x", "top": str(self.repo)}, [True]
        (run / "opts.json").write_text(json.dumps({"head": "abc", "clean": True, "key": key, "pid": 1}))
        (run / "stamp").write_text("same")
        tempo_state.add_event(self.d, ev="run", dir=str(run))

        def ends(top):
            (run / "code").write_text("0")
            (run / "steady").touch()
            (run / "result.txt").write_text("RUN: x")
            up[0] = False
            return "same"
        with mock.patch.object(tempo_run, "stamp", side_effect=ends), mock.patch.object(tempo_run, "alive", side_effect=lambda pid: up[0]):
            self.assertEqual(tempo_run.twin(self.d, key, "abc", "commit"), (run, True))  # joined: wait() prints its result
            self.assertEqual(tempo_run.twin(self.d, key, "abc", "commit"), (run, False))

    def test_only_tests_and_checks_are_reused(self):
        cfg = {"commands": {"test_one": "cd {package} && melos {tests}", "typecheck_scoped": "tsc -p {package}", "build": "npm run test-build"},
               "targets": [{"name": "web", "scoped_command": "flutter test --platform chrome {tests}"}]}
        for cmd, says in (("cd a && melos b_test.dart", "commit"), ("npx jest a.test.ts", "commit"), ("tsc -p a", "tree"), ("npm run test-build", ""),
                          ("cd a && melos b_test.dart && ./deploy", ""), ("npx jest a.test.ts > out.txt", ""), ("npm install", ""), ("npm run migrate", ""),
                          ("flutter test --platform chrome a_test.dart", ""), ("flutter test a_test.dart", "commit")):
            self.assertEqual(tempo_run.repeats(cmd, cfg), says, cmd)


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

    def test_nothing_is_chained_after_a_wait(self):
        task = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], {**self.env, "TEMPO_OWNER": "4242"})
        run = "python3 /p/tempo_run.py --task /t"
        self.assertIn("no result", self.hook(f"{run} wait /tmp/tempo-run-a --max 60 && git commit -m x", TEMPO_OWNER="4242").replace("without a result", "no result"))
        for cmd in (f"{run} wait /tmp/a 2>&1 && ls", f"{run} wait /tmp/a | tail -5 && ls"):
            self.assertIn("without a result", self.hook(cmd, TEMPO_OWNER="4242"), cmd)
        for cmd in (f"{run} wait /tmp/tempo-run-a", f"{run} wait /tmp/a || true && ls", f"cd /w && {run} wait /tmp/tempo-run-a", f"{run} -- 'make wait' && ls"):
            self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "", cmd)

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

    def test_a_ci_watch_passes_alone_and_its_denial_gives_the_command_that_does(self):
        self.session()
        watch = "python3 /p/tempo_ci.py watch --task /r/.tempo/T-001"
        for cmd in (watch, f"cd /r && {watch}", f"{watch} 2>&1", watch.replace(" --task", " \\\n  --task")):
            self.assertEqual(self.hook(cmd, bg=True, TEMPO_OWNER="4242"), "", cmd)
        for cmd in (f"{watch} && rm -rf /r/y", f"{watch} | tee /r/log", f"cd /r && ls && {watch}", f"cd $(ls) && {watch}",
                    f"{watch} $ARGS", f"{watch}\nsleep 999", f"cd /r && sleep 9 && {watch}"):
            out = self.hook(cmd, bg=True, TEMPO_OWNER="4242")
            self.assertIn('"deny"', out, cmd)
            self.assertIn("tempo_ci.py watch --task", out)
            self.assertNotIn("tempo_procs.py start", out)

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

    def test_kill_by_name_is_denied_only_in_a_tempo_session(self):
        kill = 'kill -9 $(pgrep -f "some_tester")'
        self.assertEqual(self.hook(kill), "")  # no TEMPO session: the hook does nothing
        self.session()
        out = json.loads(self.hook(kill, TEMPO_OWNER="4242"))["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("tempo_run.py stop <ID>", out["permissionDecisionReason"])
        self.assertEqual(self.hook("TEMPO_ALLOW_KILL=1 pkill -f mine", TEMPO_OWNER="4242"), "")
        spec = importlib.util.spec_from_file_location("guard_spawn", PLUGIN / "hooks" / "guard_spawn.py")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)

        def hit(command):  # as main() asks it
            return bool(guard.KILLS.search(guard.QUOTED.sub("''", command)))

        for cmd in ('cd x && sed -n 1p f; pkill -f "some_tester" -n', "killall node", "kill `pgrep node`",
                    "pgrep -f dart | xargs kill -9", "sudo pkill node", "ps ax | grep x | xargs -n1 pkill -P", "echo $(pkill -f x)"):
            self.assertTrue(hit(cmd), cmd)
        for cmd in ("kill 1234", "grep -rn pkill .", "git commit -m 'guard: deny pkill and killall'", "pgrep -fl some_tester",
                    "kill $PID; pgrep -f x"):
            self.assertFalse(hit(cmd), cmd)

if __name__ == "__main__":
    unittest.main()
