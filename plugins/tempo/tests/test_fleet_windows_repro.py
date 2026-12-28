"""Reproduction of GitHub issue #253: fleet and campaign workers on Windows (Herdr, Windows PowerShell 5.1).

No Windows machine is needed: the class simulates what differs there (the platform the scripts see, how PowerShell 5.1
runs an argv, the cp1252 default encoding) and asserts what reaches `claude` or the record, not how the code gets it
there. It runs on the fakes of test_fleet.py and test_campaign.py: no real session, terminal or fleet is touched.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import contextlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_campaign as C  # noqa: E402  (the modules, not their classes: unittest would run those here too)
import test_fleet as F  # noqa: E402
import tempo_os  # noqa: E402  (test_fleet put the scripts folder on sys.path)
import tempo_usage  # noqa: E402

tempo_fleet, tc = F.tempo_fleet, C.tc


class FleetOnWindows(F.Base):
    # Records how it was started, and reads --settings as Claude Code does: a file's path, or inline JSON.
    CLAUDE = r'''#!PY
import json, os, sys
a = sys.argv[1:]
v = a[a.index("--settings") + 1] if "--settings" in a[:-1] else None
got = None
try:
    got = json.load(open(v, encoding="utf-8")) if v and os.path.isfile(v) else json.loads(v or "")
except ValueError:
    pass
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "claude.json"), "w") as f:
    json.dump({"argv": a, "fleet": os.environ.get("TEMPO_FLEET"), "settings": got}, f)
if got is None:
    sys.stderr.write("Error: Settings file not found: %s\n" % v); sys.exit(1)
'''
    PS_PROMPT = "PS C:\\repo> "

    # ---- the simulated machine
    @contextlib.contextmanager
    def windows(self):
        """The scripts see Windows (os.name, sys.platform, platform.system, tempo_os.WINDOWS). tempo_os's own locks
        and processes keep running their POSIX code, since msvcrt and kernel32 do not exist here."""
        def posix(fn):
            def call(*a, **k):
                with mock.patch.object(tempo_os, "WINDOWS", False):
                    return fn(*a, **k)
            return call

        def seen_as(mod, **over):
            m = types.ModuleType(mod.__name__)
            m.__dict__.update(vars(mod))
            m.__dict__.update(over)
            return m
        with contextlib.ExitStack() as s:
            for name in ("lock", "alive", "kill", "spawn"):
                s.enter_context(mock.patch.object(tempo_os, name, posix(getattr(tempo_os, name))))
            s.enter_context(mock.patch.object(tempo_os, "WINDOWS", True))
            s.enter_context(mock.patch.object(platform, "system", lambda: "Windows"))
            for mod in (tempo_fleet, tc, tempo_os):
                s.enter_context(mock.patch.object(mod, "os", seen_as(os, name="nt")))
                s.enter_context(mock.patch.object(mod, "sys", seen_as(sys, platform="win32")))
            yield

    @staticmethod
    def native_args(args):
        """The argv a program gets from Windows PowerShell 5.1: each argument with a space outside quotes is wrapped
        in quotes, quotes inside it are not escaped, and the program's C runtime splits the joined line again."""
        words = []
        for a in args:
            inside = wrap = False
            for i, ch in enumerate(a):
                if ch == '"' and (len(a[:i]) - len(a[:i].rstrip("\\"))) % 2 == 0:
                    inside = not inside
                elif ch.isspace() and not inside:
                    wrap = True
            words.append(f'"{a}"' if wrap else a)
        line, out, cur, quoted, i = " ".join(words), [], None, False, 0
        while i < len(line):
            n = 0
            while i < len(line) and line[i] == "\\":
                n, i = n + 1, i + 1
            if i < len(line) and line[i] == '"':
                cur = (cur or "") + "\\" * (n // 2)
                if n % 2:
                    cur += '"'
                else:
                    quoted = not quoted
                i += 1
                continue
            if n:
                cur = (cur or "") + "\\" * n
                continue
            if line[i].isspace() and not quoted:
                if cur is not None:
                    out.append(cur)
                cur = None
            else:
                cur = (cur or "") + line[i]
            i += 1
        return out + ([cur] if cur is not None else [])

    def powershell(self, argv, env=None, with_env_exe=False):
        """Run argv as Herdr does there, `& 'argv0' 'argv1' ...`: (what claude saw or None, the screen). Its PATH
        holds claude, and `env` only with with_env_exe (a machine with Git's usr/bin on PATH)."""
        path = self.tmp / f"winpath-{time.time_ns()}"
        path.mkdir()
        (path / "claude").write_text(self.CLAUDE.replace("#!PY", "#!" + F.PY, 1))
        (path / "claude").chmod(0o755)
        if with_env_exe:
            (path / "env").symlink_to(shutil.which("env"))
        prog = shutil.which(argv[0], path=str(path))
        if not prog:
            return None, (f"& : The term '{argv[0]}' is not recognized as the name of a cmdlet, function, script "
                          f"file, or operable program.")
        r = subprocess.run([prog, *self.native_args(argv[1:])], capture_output=True, text=True, cwd=str(self.repo),
                           env={"PATH": str(path), "HOME": str(self.tmp), **(env or {})}, timeout=60)
        seen = path / "claude.json"
        return json.loads(seen.read_text()) if seen.exists() else None, r.stdout + r.stderr

    def launched(self, route):
        """(key, argv, env) the backend was given for a worker launched on this route on Windows."""
        key = {"hc run": "K-RUN", "herdr space": "K-SPACE", "tmux": "K-TMUX"}[route]
        if route == "herdr space":
            self.herdr_up()
        rec = self.record(key, backend="tmux" if route == "tmux" else "hc")
        with self.windows():
            rec = tempo_fleet.launch(rec)
        self.assertTrue(rec.get("terminal"), rec.get("reason"))
        if route != "tmux":
            return key, self.hc()["terms"][rec["terminal"]]["argv"], {}
        calls = [json.loads(x) for x in (self.fake / "tmux-calls.txt").read_text().splitlines()]
        a, env = next(c for c in calls if c[0] == "new-session")[1:], {}
        while a and a[0].startswith("-"):  # new-session's own options, -e K=V among them
            if a[0] == "--":
                a = a[1:]
                break
            if a[0] == "-e":
                env.update([a[1].split("=", 1)])
            a = a[1:] if a[0] in ("-d", "-A", "-D", "-E", "-P", "-X") else a[2:]
        return key, a, env

    @contextlib.contextmanager
    def cp1252(self):
        """Windows' default: a pipe opened as text with no encoding named decodes as cp1252. The fakes write UTF-8."""
        class Popen(subprocess.Popen):
            def __init__(self, *a, **k):
                if (k.get("text") or k.get("universal_newlines") or k.get("errors")) and not k.get("encoding"):
                    k["encoding"] = "cp1252"
                super().__init__(*a, **k)
        with mock.patch.object(subprocess, "Popen", Popen), mock.patch.dict(os.environ, PYTHONIOENCODING="utf-8"):
            yield

    def camp(self, plan_nodes, cap=3, **settings):
        """A campaign on test_campaign.py's fake fleet, in its own temp folders."""
        c = C.Base("run_main")
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.cap = cap
        c.campaign(c.plan(plan_nodes), **settings)
        return c

    def aborted(self, **settings):
        """The reported campaign: four ABORTED nodes of weight 4 (w16) under a cap of 6, and a light node E."""
        c = self.camp([C.node(x, weight=4) for x in "ABCD"] + [C.node("E", weight=1)], cap=10, max_weight=6,
                      **settings)
        r = c.rec()
        for x in "ABCD":
            r["nodes"][x].update(status="ABORTED", reason="stopped by you", started_at=c.clock - 60,
                                 ended_at=c.clock, fleet_created=c.clock - 60)
            c.fleet_set(x, status="ABORTED", created=c.clock - 60)
        tc._save(r)
        return c

    @staticmethod
    def retry(c, nid):
        """`retry` as you type it; it may run the node, queue it or refuse it."""
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            tc.main(["retry", "camp-1", nid])

    # ---- DW-1, DW-2: the launch
    def test_a_worker_starts_when_powershell_runs_its_argv(self):
        for route in ("hc run", "herdr space", "tmux"):
            with self.subTest(route=route):
                key, argv, env = self.launched(route)
                seen, screen = self.powershell(argv, env)
                self.assertIsNotNone(seen, f"claude never started; the terminal shows: {screen}")
                self.assertEqual(seen["fleet"], key, "claude started without the worker's fleet environment")

    def test_the_settings_reach_claude_intact(self):
        home = self.tmp / "claude-home"
        home.mkdir()
        (home / "settings.json").write_text(json.dumps({"enabledPlugins": {"ponytail@x": True, "tempo@x": True}}))
        key, argv, env = self.launched("hc run")
        seen, screen = self.powershell(argv, env, with_env_exe=True)  # past DW-1, as the reporter's local patch was
        self.assertIsNotNone(seen, screen)
        got = seen["settings"]
        self.assertIsNotNone(got, f"claude could not read --settings: {screen[:300]}")
        self.assertEqual(got["enabledPlugins"], {"ponytail@x": False})
        self.assertEqual(got["outputStyle"], "default")
        self.assertIs(got["skipDangerousModePermissionPrompt"], True)
        self.assertIn("tempo_usage.py", got["statusLine"]["command"])

    # ---- DW-3: the encoding
    def test_the_supervisor_reads_a_terminal_as_utf8(self):
        text = "\u25cf Bash(ls)\n  \u23bf  done"
        rec = self.record(terminal="t1")
        (self.fake / "hc.json").write_text(json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "working", "turn": 1, "screen": text}}}))
        with self.cp1252():
            try:
                screen = tempo_fleet.Hc().read(rec)
            except (UnicodeDecodeError, AttributeError) as e:
                self.fail(f"the supervisor cannot read the terminal: {type(e).__name__}: {e}")
        self.assertEqual(screen.strip(), text)

    def test_the_ci_watch_verdict_is_read_as_utf8(self):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next",
                   "CI-WAIT: watch PR 7")
        ci = self.tmp / "ci.py"
        ci.write_text("import sys\nsys.stdout.buffer.write('RED: \\u25cf build failed\\n'.encode('utf-8'))\n")
        rec = self.record(backend="headless", status="CI-WAIT", task="T-001", task_dir=str(d))
        with self.cp1252(), mock.patch.object(tempo_fleet, "CI_PY", ci):
            try:
                tempo_fleet.ci_step(rec, tempo_fleet.task_state(rec))
            except (UnicodeDecodeError, AttributeError) as e:
                self.fail(f"the supervisor cannot read the CI watch: {type(e).__name__}: {e}")
        self.assertIn("RED: \u25cf build failed", tempo_fleet.load("K-1").get("pending") or "")

    # ---- DW-4: a live worker missing from one read
    def test_a_live_worker_missing_from_one_read_is_not_failed(self):
        c = self.camp([C.node("A")], retries=0)
        c.tick()
        c.tick()
        self.assertEqual(c.st("A"), "RUNNING")
        real, missed = tc.fleet, []

        def one_miss(*args, **kw):  # the list misses A once; `status A` still answers
            r = real(*args, **kw)
            if args == ("status", "--json") and not missed:
                missed.append(1)
                return subprocess.CompletedProcess(r.args, 0, "[]", "")
            return r
        with mock.patch.object(tc, "fleet", one_miss):
            c.tick()
        self.assertEqual(missed, [1])
        n = c.rec()["nodes"]["A"]
        self.assertNotEqual((n["status"], n["reason"]), ("FAILED", "fleet record gone"),
                            "a live worker was marked FAILED after one missed read")
        c.tick()
        self.assertEqual((c.st("A"), c.rec()["state"]), ("RUNNING", "RUNNING"))
        self.assertEqual((c.started(), c.calls("resume")), (["A"], []))

    # ---- DW-5: a worker that never started
    def test_a_worker_at_a_shell_prompt_with_no_turns_is_reported_as_not_started(self):
        hc = self.bin / "hc"  # `hc get` names no agent for a terminal that holds only a shell
        body = hc.read_text()
        self.assertIn('{"app": "claude-code", ', body)
        hc.write_text(body.replace('{"app": "claude-code", ', '{"app": None, '))
        screens = {
            "env not found": "& : The term 'env' is not recognized as the name of a cmdlet, function, script file, or "
                             "operable program.\nAt line:1 char:3\n",
            "claude exited": "Error: Settings file not found: C:\\repo\\{enabledPlugins: {}, outputStyle: default}\n"}
        for name, error in screens.items():
            with self.subTest(screen=name):
                t0 = time.time() - 14 * 60  # the report: RUNNING with 0 turns for 14 minutes
                self.record(terminal="t1", created=t0, launched=t0, runs=[
                    {"start": t0, "backend": "hc", "terminal": "t1", "session_id": "sid", "turns": 0}])
                (self.fake / "hc.json").write_text(json.dumps({"next": 2, "sent": [], "terms": {"t1": {
                    "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
                    "status": "idle", "turn": 0, "screen": error + self.PS_PROMPT}}}))
                for _ in range(3):  # a fix may want to see the prompt more than once
                    rec = tempo_fleet.load("K-1")
                    if rec["status"] == "RUNNING":
                        tempo_fleet.session_step(rec)
                rec = tempo_fleet.load("K-1")
                self.assertIn(rec["status"], ("STALLED", "FAILED"),
                              "claude never started, 0 turns in 14 minutes, and the fleet still reports the worker as")
                self.assertRegex(rec["reason"] or "", r"(?i)start|launch")

    def test_a_worker_with_a_task_at_a_shell_prompt_is_reported_as_ended(self):
        d = self.task("K-1")
        self.record(terminal="t1", launched=time.time() - 600, task="T-001", task_dir=str(d), runs=[
            {"start": time.time() - 600, "backend": "hc", "terminal": "t1", "session_id": "sid"}])
        got = []
        for screen in ("> ", self.PS_PROMPT, "> ", self.PS_PROMPT, self.PS_PROMPT):  # hc names no process here
            (self.fake / "hc.json").write_text(json.dumps({"next": 2, "sent": [], "terms": {"t1": {
                "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
                "status": "working", "turn": 5, "screen": screen}}}))
            tempo_fleet.session_step(tempo_fleet.load("K-1"))
            got.append(tempo_fleet.load("K-1")["status"])
        self.assertEqual(got, ["RUNNING"] * 4 + ["STALLED"])
        self.assertIn("its Claude process ended", tempo_fleet.load("K-1")["reason"])
        with mock.patch.object(tempo_fleet, "ensure_supervisor"), mock.patch("builtins.print"):
            tempo_fleet.main(["resume", "K-1", "--", "go on"])
        self.assertEqual((json.loads((self.fake / "hc.json").read_text())["sent"], tempo_fleet.load("K-1")["status"]),
                         ([], "RELAUNCH"))

    # ---- DW-6: retry by you
    def test_retry_by_you_respects_the_weight_cap(self):
        c = self.aborted()
        c.tick()
        c.tick()
        self.assertEqual(c.st("E"), "RUNNING")

        def at_work():
            return {k for k, r in c.fleet_state()["records"].items() if r["status"] == "RUNNING"}
        peak = 0
        for x in "ABCD":
            self.retry(c, x)
            c.tick()
            peak = max(peak, sum(c.rec()["weights"][k] for k in at_work()))
        self.assertTrue(at_work() & set("ABCD"), "one retried node fits under the cap and must run")
        self.assertLessEqual(peak, 6, f"retry ran {sorted(at_work())} at w{peak}, over max_weight 6")

    def test_retry_by_you_starts_nothing_during_a_usage_limit(self):
        c = self.aborted()
        tempo_usage.store({"seven_day": {"used_pct": 97, "resets_at": c.clock + 3 * 86400}}, c.clock, "statusline")
        c.tick()
        self.assertEqual(c.rec()["state"], "LIMIT")
        for x in "ABCD":
            self.retry(c, x)
        c.tick()
        self.assertEqual(c.rec()["state"], "LIMIT")
        ran = [call[:2] for call in c.calls("resume") + c.calls("start")]
        self.assertEqual(ran, [], "retry started workers while the campaign was in LIMIT")

    # ---- DW-7: the python3 hardcode
    def test_no_printed_or_documented_command_needs_python3_on_path(self):
        bare = re.compile(r"(?:^|\s)python3\s")  # the bare name: the Microsoft Store alias on a stock Windows
        with self.windows():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                tempo_fleet.print_notify("K-1")  # what start, answer and resume print last
            campaign = tc.watch_cmd("--watch")
        self.assertIn("status --watch", out.getvalue())
        with self.subTest(where="fleet NOTIFY line"):
            self.assertNotRegex(out.getvalue(), bare)
        with self.subTest(where="campaign watcher command"):
            self.assertNotRegex(campaign, bare)
        with self.subTest(where="commands/fleet.md step 1"):
            line = next(x for x in (F.PLUGIN / "commands" / "fleet.md").read_text(encoding="utf-8").splitlines()
                        if x.strip().startswith("- `<fleet>` is "))
            self.assertNotIn("`<fleet>` is `python3 ", line)


if __name__ == "__main__":
    unittest.main()
