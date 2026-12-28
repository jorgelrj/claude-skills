"""Tests for tempo_notify_install.py: `tempo_notify.py install|uninstall|status` for launchd, a systemd user timer and cron.

Run: python3 -m unittest discover -s <plugin>/tests -p test_notify_install.py
Nothing here touches the real LaunchAgents folder, the user's crontab or systemd: HOME, TEMPO_CACHE and TEMPO_NOTIFY_FILE
point at a temp folder, and recording stubs of `launchctl`, `systemctl`, `crontab` and `uv` come first on PATH. The Linux and
Windows paths are proven by parsing the files written and by patching `sys.platform` (no such host here).
"""
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import _inproc  # noqa: E402
import state_seed  # noqa: E402
import tempo_state  # noqa: E402
import tempo_notify as N  # noqa: E402
import tempo_notify_install as I  # noqa: E402
import tempo_procs  # noqa: E402

NOTIFY = SCRIPTS / "tempo_notify.py"
SECRETS = ("aQA", "uQA", "xoxb-QA", "B0/QA")
SECRET_VARS = ("TEMPO_PUSHOVER_USER_KEY", "TEMPO_PUSHOVER_APP_TOKEN", "TEMPO_SLACK_WEBHOOK_URL", "TEMPO_SLACK_BOT_TOKEN")


def script(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-install-test-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.cache, self.bin = self.tmp / "home", self.tmp / "cache", self.tmp / "bin"
        self.repo = self.tmp / "repo"
        for d in (self.home, self.bin, self.repo / ".tempo"):
            d.mkdir(parents=True)
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\n")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.calls = self.tmp / "calls.log"
        self.crontab = self.tmp / "crontab.txt"
        self.notify_file = self.tmp / "notify.yaml"
        script(self.bin / "launchctl", f'echo "launchctl $*" >> "{self.calls}"\n')
        script(self.bin / "systemctl", f'echo "systemctl $*" >> "{self.calls}"\n')
        script(self.bin / "crontab", f'if [ "$1" = "-l" ]; then [ -f "{self.crontab}" ] && cat "{self.crontab}" || {{ echo "no crontab for test" >&2; exit 1; }}; '
                                     f'else cat > "{self.crontab}"; fi\n')
        self.uv = self.bin / "uv"  # forwards `uv run --quiet <script> ...` to this python, which has yaml and jsonschema
        script(self.uv, f'echo "uv $*" >> "{self.calls}"\nshift; shift\nexec "{sys.executable}" "$@"\n')
        base = "/usr/bin:/bin"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("TEMPO_") and k not in ("XDG_CONFIG_HOME",)}
        self.env.update({"HOME": str(self.home), "TEMPO_CACHE": str(self.cache), "TEMPO_NOTIFY_FILE": str(self.notify_file),
                         "TMPDIR": str(self.tmp), "PATH": f"{self.bin}{os.pathsep}{base}"})

    def cli(self, *args, env=None):
        e = {**self.env, **(env or {})}
        return _inproc.run_main(N.main, [*args], env=e, cwd=self.repo,
                                patches=((tempo_procs, "HOME_CACHE", Path(e["TEMPO_CACHE"])),))

    def called(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def plist(self, label="tempo.notify"):
        return self.home / "Library" / "LaunchAgents" / f"{label}.plist"

    def shim(self):
        return self.cache / "notify" / "tick.py"


class FixedPython(Base):
    """An install that starts on an affected Python leaves the job and runner.json a fixed one."""

    def test_the_job_can_run_with_uv_or_a_python_that_has_the_packages(self):
        for how, has, ok in ((["uv", "run", "--quiet"], False, True), (["/a/python"], True, True),
                             (["/a/python"], False, False)):
            with self.subTest(how=how, has=has), mock.patch.object(tempo_procs, "config_python", return_value=how), \
                    mock.patch.object(tempo_procs, "has_packages", return_value=has):
                said = I.interpreter_problem()
                self.assertEqual(said is None, ok, said)

    @unittest.skipIf(os.name == "nt", "shell scripts as interpreters")
    def test_the_job_s_own_path_decides(self):
        """The job puts the folder of its interpreter before the installer's PATH, but for its first entry."""
        self.uv.unlink()
        first, good, own = (self.tmp / n for n in ("first", "good", "own"))
        for folder in (first, good, own):
            folder.mkdir()
        script(good / "python3", "exit 0\n")
        script(own / "python3", "exit 1\n")
        script(own / "py", "exit 1\n")
        env = {**self.env, "PATH": os.pathsep.join([str(first), str(good), "/usr/bin", "/bin"])}
        with mock.patch.object(sys, "executable", str(own / "py")), mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(tempo_procs.config_python(), [str(good / "python3")])  # the installer would have it
            self.assertIn("cannot install", I.interpreter_problem() or "")

    @unittest.skipIf(os.name == "nt", "a link as the other Python")
    def test_the_job_and_the_runner_name_the_fixed_python(self):
        fixed = self.tmp / "fixed" / "python3"
        fixed.parent.mkdir()
        fixed.symlink_to(os.path.realpath(sys.executable))
        site = self.tmp / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(
            "import sqlite3, sys\n"
            f"if not sys.executable.startswith({str(fixed.parent)!r}):\n"
            "    sqlite3.sqlite_version_info, sqlite3.sqlite_version = (3, 51, 0), '3.51.0'\n")
        machine = self.tmp / "machine"
        machine.mkdir()
        (machine / "python.json").write_text(json.dumps({"path": str(fixed), "sqlite": "x"}))
        r = subprocess.run([sys.executable, str(NOTIFY), "install", "--scheduler", "launchd"],
                           capture_output=True, text=True, cwd=self.repo,
                           env={**self.env, "PYTHONPATH": str(site), "TEMPO_MACHINE_FILE": str(machine / "machine.json")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(plistlib.loads(self.plist().read_bytes())["ProgramArguments"], [str(fixed), str(self.shim())])
        self.assertEqual(json.loads((self.cache / "notify" / "runner.json").read_text())["python"], str(fixed))


class Launchd(Base):
    def test_dry_run_plist(self):
        r = self.cli("install", "--scheduler", "launchd", "--dry-run", "--every", "7")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(str(self.plist()), r.stdout)
        self.assertIn("launchctl bootstrap", r.stdout)
        self.assertFalse(self.plist().exists() or self.shim().exists() or self.called() and any("launchctl" in c for c in self.called()))
        start = r.stdout.index("<?xml")
        end = r.stdout.index("</plist>") + len("</plist>")
        d = plistlib.loads(r.stdout[start:end].encode())
        self.assertEqual(d["Label"], "tempo.notify")
        self.assertEqual(d["ProgramArguments"], [sys.executable, str(self.shim())])
        self.assertEqual(d["StartInterval"], 420)
        self.assertIs(d["RunAtLoad"], True)
        e = d["EnvironmentVariables"]
        self.assertIn(str(self.bin), e["PATH"].split(":"))
        self.assertEqual((e["HOME"], e["TEMPO_CACHE"], e["TEMPO_NOTIFY_FILE"]), (str(self.home), str(self.cache), str(self.notify_file)))
        self.assertNotIn("TEMPO_NOTIFY_NOW", e)
        self.assertEqual(d["StandardOutPath"], str(self.cache / "notify" / "launchd.out.log"))
        self.assertEqual(d["StandardErrorPath"], str(self.cache / "notify" / "launchd.err.log"))

    def test_default_interval_is_tick_minutes_times_60(self):
        self.notify_file.write_text("tick_minutes: 3\n")
        self.notify_file.chmod(0o600)
        r = self.cli("install", "--scheduler", "launchd", "--label", "tempo.notify.t", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = plistlib.loads(r.stdout[r.stdout.index("<?xml"):r.stdout.index("</plist>") + 8].encode())
        self.assertEqual((d["Label"], d["StartInterval"]), ("tempo.notify.t", 180))

    def test_install_uninstall_with_stub_launchctl(self):
        env = {"TEMPO_PUSHOVER_API": "http://127.0.0.1:9", "TEMPO_NOTIFY_NOW": "2026-12-18 10:16"}
        r = self.cli("install", "--scheduler", "launchd", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        uid = os.getuid()
        self.assertTrue(self.plist().exists() and self.shim().exists())
        self.assertEqual(json.loads((self.cache / "notify" / "runner.json").read_text())["script"], str(NOTIFY))
        d = plistlib.loads(self.plist().read_bytes())
        self.assertEqual(d["EnvironmentVariables"]["TEMPO_PUSHOVER_API"], "http://127.0.0.1:9")
        self.assertEqual(d["EnvironmentVariables"]["TEMPO_NOTIFY_NOW"], "2026-12-18 10:16")
        lc = [c for c in self.called() if c.startswith("launchctl")]
        self.assertEqual(lc, [f"launchctl bootout gui/{uid}/tempo.notify", f"launchctl bootstrap gui/{uid} {self.plist()}"])
        # a second install replaces the job in place
        self.assertEqual(self.cli("install", "--scheduler", "launchd").returncode, 0)
        self.assertEqual(len([c for c in self.called() if "bootout" in c]), 2)
        # an unrelated job's file is kept
        other = self.plist("other.job")
        other.write_text("x")
        s = self.cli("status")
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertIn("last tick: never", s.stdout)
        (self.cache / "notify" / "tick.log").write_text("2026-12-18 10:15 tick: 1 waits, 1 sent\n2026-12-18 10:20 tick: 0 waits, 0 sent\n")
        self.assertIn("last tick: 2026-12-18 10:20", self.cli("status").stdout)
        if sys.platform == "darwin":  # status looks for the schedulers of this host: launchd only on macOS
            self.assertIn("installed: yes", s.stdout)
            self.assertIn("launchd", s.stdout)
        u = self.cli("uninstall", "--scheduler", "launchd")
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertFalse(self.plist().exists() or self.shim().exists())
        self.assertTrue(other.exists())
        self.assertEqual(self.called()[-1], f"launchctl bootout gui/{uid}/tempo.notify")
        self.assertIn("installed: no", self.cli("status").stdout)

    def test_job_env_carries_xdg_and_no_slack_channel(self):
        extra = {"XDG_CONFIG_HOME": str(self.tmp / "xdg"), "TEMPO_SLACK_CHANNEL": "C0QA", "TEMPO_SLACK_BOT_TOKEN": "xoxb-QA",
                 "TEMPO_PUSHOVER_USER_KEY": "uQA", "TEMPO_PUSHOVER_APP_TOKEN": "aQA", "TEMPO_SLACK_WEBHOOK_URL": "https://h/B0/QA"}
        for sched in ("launchd", "systemd", "cron"):
            self.assertEqual(self.cli("install", "--scheduler", sched, env=extra).returncode, 0)
        e = plistlib.loads(self.plist().read_bytes())["EnvironmentVariables"]
        svc = (self.home / ".config" / "systemd" / "user" / "tempo-notify.service").read_text()
        (cron,) = [x for x in self.crontab.read_text().splitlines() if "tempo-notify" in x]
        self.assertEqual(e["XDG_CONFIG_HOME"], extra["XDG_CONFIG_HOME"])
        self.assertNotIn("TEMPO_SLACK_CHANNEL", e)
        for text in (svc, cron):
            self.assertIn(extra["XDG_CONFIG_HOME"], text)
            self.assertNotIn("TEMPO_SLACK_CHANNEL", text)
        for v in SECRET_VARS:
            self.assertNotIn(v, e)
            self.assertNotIn(v, svc + cron)
        for text in (svc, cron, json.dumps(e)):
            for sec in SECRETS:
                self.assertNotIn(sec, text)
        # unset: the XDG folder is not baked
        self.assertEqual(self.cli("install", "--scheduler", "launchd").returncode, 0)
        e = plistlib.loads(self.plist().read_bytes())["EnvironmentVariables"]
        self.assertNotIn("XDG_CONFIG_HOME", e)

    def test_dry_run_writes_no_runner_record(self):
        r = self.cli("install", "--scheduler", "launchd", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.cache / "notify" / "runner.json").exists())
        self.assertFalse(self.cache.exists() and any(self.cache.rglob("*")))
        self.assertEqual(self.cli("uninstall", "--scheduler", "launchd").returncode, 0)
        self.assertFalse((self.cache / "notify" / "runner.json").exists())

    def test_uninstall_keeps_a_shim_another_label_runs(self):
        for label in ("tempo.notify", "tempo.notify.qa"):
            self.assertEqual(self.cli("install", "--scheduler", "launchd", "--label", label).returncode, 0)
        u = self.cli("uninstall", "--scheduler", "launchd", "--label", "tempo.notify.qa")
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertTrue(self.shim().exists() and not self.plist("tempo.notify.qa").exists())
        self.assertIn(f"kept {self.shim()}: still run by tempo.notify", u.stdout)
        u = self.cli("uninstall", "--scheduler", "launchd")
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertFalse(self.shim().exists())

    def test_every_below_one_is_refused(self):
        for n in ("0", "-3"):
            r = self.cli("install", "--scheduler", "launchd", "--every", n)
            self.assertEqual(r.returncode, 1)
            self.assertIn("--every must be at least 1", r.stdout)
        self.assertFalse(self.plist().exists() or self.shim().exists() or self.cache.exists())

    def test_refuses_without_uv_or_yaml(self):
        (self.bin / "uv").unlink()
        script(self.bin / "python3", 'exit 1\n')  # first on PATH: a python3 of this machine may have the packages
        broken = self.tmp / "py"
        script(broken, 'exit 1\n')
        with mock.patch.object(sys, "executable", str(broken)), mock.patch.dict(os.environ, self.env, clear=True), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = I.main(["install", "--scheduler", "launchd"])
        self.assertEqual(code, 1)
        self.assertIn("uv", out.getvalue() + err.getvalue())
        self.assertIn("pip install pyyaml jsonschema", out.getvalue() + err.getvalue())
        self.assertFalse(self.plist().exists() or self.shim().exists())
        self.assertEqual(self.called(), [])
        # with uv on PATH the same python is accepted
        script(self.bin / "uv", 'exit 0\n')
        with mock.patch.object(sys, "executable", str(broken)), mock.patch.dict(os.environ, self.env, clear=True), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = I.main(["install", "--scheduler", "launchd", "--dry-run"])
        self.assertEqual(code, 0)

    def test_warns_when_a_secret_comes_from_the_env(self):
        self.notify_file.write_text("desktop:\n  enabled: true\n")
        self.notify_file.chmod(0o600)
        env = {"TEMPO_PUSHOVER_USER_KEY": "uQA", "TEMPO_PUSHOVER_APP_TOKEN": "aQA", "TEMPO_SLACK_WEBHOOK_URL": "https://h/B0/QA",
               "TEMPO_NOTIFY_NOW": "2026-12-18 10:00"}
        r = self.cli("install", "--scheduler", "launchd", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.plist().exists())  # still installs
        lines = [x for x in r.stdout.splitlines() if x.startswith("WARN: notify.")]
        nf = str(self.notify_file)
        self.assertEqual(sorted(lines), sorted([
            f"WARN: notify.pushover.user_key comes from env TEMPO_PUSHOVER_USER_KEY, which the scheduled job does not have: reminders will skip pushover; put it in {nf}",
            f"WARN: notify.pushover.app_token comes from env TEMPO_PUSHOVER_APP_TOKEN, which the scheduled job does not have: reminders will skip pushover; put it in {nf}"]))
        # TEMPO_SLACK_WEBHOOK_URL is no longer read: no Slack WARN
        self.assertFalse([x for x in r.stdout.splitlines() if x.startswith("WARN: notify.slack.")])
        s = self.cli("status", env=env)
        self.assertEqual([x for x in s.stdout.splitlines() if x.startswith("WARN: notify.")], lines)

    def test_warns_for_an_env_reference(self):
        self.notify_file.write_text("pushover:\n  user_key: uQA\n  app_token: ${env:MY_TOKEN}\n")
        self.notify_file.chmod(0o600)
        r = self.cli("install", "--scheduler", "launchd", "--dry-run", env={"MY_TOKEN": "aQA"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARN: notify.pushover.app_token comes from ${env:MY_TOKEN}, which the scheduled job does not have: "
                      f"reminders will skip pushover; put it in {self.notify_file}", r.stdout)
        self.assertNotIn("notify.pushover.user_key comes", r.stdout)

    def test_no_warning_for_a_secret_in_the_file_or_a_disabled_channel(self):
        self.notify_file.write_text("pushover:\n  user_key: uQA\n  app_token: aQA\nslack:\n  enabled: false\n")
        self.notify_file.chmod(0o600)
        r = self.cli("install", "--scheduler", "launchd", "--dry-run", env={"TEMPO_SLACK_WEBHOOK_URL": "https://h/B0/QA"})
        self.assertNotIn("WARN: notify.", r.stdout)


class BakedEnv(Base):
    def test_the_job_keeps_the_variables_that_name_the_store(self):
        kept = {"TEMPO_CACHE": str(self.cache), "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json"),
                "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_CHECKOUT_STORE": "1",
                "XDG_CONFIG_HOME": str(self.tmp / "xdg")}
        r = self.cli("install", "--scheduler", "launchd", env=kept)
        self.assertEqual(r.returncode, 0, r.stderr)
        e = plistlib.loads(self.plist().read_bytes())["EnvironmentVariables"]
        self.assertEqual({k: e.get(k) for k in kept}, kept)


class Destinations(Base):
    def project(self, name, dest=None):
        d = self.tmp / name
        (d / ".tempo").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        body = "version: 1\n" + (f"notify:\n  slack: {{destination: {dest}}}\n" if dest else "")
        (d / ".tempo" / "config.yaml").write_text(body)
        return d

    def register(self, key, folder):
        """A task `key` inside `folder`, so that the project of `folder` is one TEMPO knows."""
        state_seed.seed_task(folder, key, {"status": "RUNNING"}, cache=self.cache)

    def write(self, text):
        self.notify_file.write_text(text)
        self.notify_file.chmod(0o600)

    def lines(self, r):
        return [x for x in r.stdout.splitlines() if x.startswith("WARN: Slack destination '")]

    def runs(self):
        return self.runs_env({})

    def runs_env(self, env):
        return (self.cli("status", env=env), self.cli("install", "--dry-run", "--scheduler", "cron", env=env))

    def test_status_and_install_warn_for_an_unreferenced_destination(self):
        self.write("slack_destinations:\n  acme: {webhook_url: https://h/A}\n  ws: {webhook_url: https://h/W}\n"
                   "slack:\n  webhook_url: https://h/L\n")
        self.register("t1", self.project("pa", "acme"))
        for r in self.runs():
            self.assertEqual(r.returncode, 0, r.stderr)
            nf = str(self.notify_file)
            self.assertEqual(self.lines(r), [
                f"WARN: Slack destination 'default' in {nf} is named by no repo TEMPO knows, so nothing is sent to it. "
                "To use it, add to the repo's .tempo/config.yaml: notify: {slack: {destination: default}}",
                f"WARN: Slack destination 'ws' in {nf} is named by no repo TEMPO knows, so nothing is sent to it. "
                "To use it, add to the repo's .tempo/config.yaml: notify: {slack: {destination: ws}}"])
        # the current repo names default: no line for it
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnotify:\n  slack: {destination: default}\n")
        for r in self.runs():
            self.assertEqual([x.split("'")[1] for x in self.lines(r) if "is named by no repo" in x], ["ws"])

    def test_an_env_only_destination_secret_warns(self):
        self.write("slack_destinations:\n  beta: {webhook_url: \"${env:QA_HOOK_B}\"}\n")
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnotify:\n  slack: {destination: beta}\n")
        env = {"QA_HOOK_B": "https://h/B0/QA", "TEMPO_SLACK_CHANNEL": "C0QA"}
        for r in (self.cli("status", env=env), self.cli("install", "--dry-run", "--scheduler", "cron", env=env)):
            self.assertIn("WARN: Slack destination 'beta': webhook_url comes from ${env:QA_HOOK_B}, which the scheduled job does not "
                          f"have: reminders and digests send nothing to it; put it in {self.notify_file}", r.stdout)
            self.assertEqual([x for x in r.stdout.splitlines() if "is named by no repo" in x], [])
            self.assertNotIn("WARN: notify.slack.", r.stdout)
            self.assertNotIn("https://h/B0/QA", r.stdout)
        out = self.cli("install", "--dry-run", "--scheduler", "cron", env=env).stdout
        (cron,) = [x for x in out.splitlines() if x.startswith("*/")]
        self.assertNotIn("TEMPO_SLACK_CHANNEL", cron)  # the WARN may name the variable: it says it is not read

    def test_the_env_only_line_says_what_the_job_still_sends(self):
        self.write("slack_destinations:\n  acme: {webhook_url: https://h/A, mention: \"${env:QA_MENTION}\"}\n"
                   "  both: {webhook_url: https://h/W, bot_token: \"${env:QA_BOT}\", channel: C1}\n"
                   "  bot: {bot_token: xoxb-QA, channel: \"${env:QA_CH}\"}\n"
                   "  \"off\": {enabled: false, webhook_url: \"${env:QA_HOOK_OFF}\"}\n")
        nf = self.notify_file
        still = "reminders and digests still reach Slack without it"
        none = "reminders and digests send nothing to it"
        want = sorted([
            f"WARN: Slack destination 'acme': mention comes from ${{env:QA_MENTION}}, which the scheduled job does not have: {still}; put it in {nf}",
            f"WARN: Slack destination 'both': bot_token comes from ${{env:QA_BOT}}, which the scheduled job does not have: {still}; put it in {nf}",
            f"WARN: Slack destination 'bot': channel comes from ${{env:QA_CH}}, which the scheduled job does not have: {none}; put it in {nf}"])
        for env in ({"QA_MENTION": "U0QA", "QA_BOT": "xoxb-QA2", "QA_CH": "C0QA"}, {}):
            for r in self.runs_env(env):
                self.assertEqual(r.returncode, 0, r.stderr)
                got = sorted(x for x in r.stdout.splitlines() if "comes from ${env:" in x and x.startswith("WARN: Slack destination '"))
                self.assertEqual(got, want)
                self.assertNotIn("Slack destination 'off': ", "\n".join(x for x in r.stdout.splitlines() if "comes from" in x))
                for bad in ("reminders will skip", "xoxb-QA", "U0QA", "C0QA"):
                    self.assertNotIn(bad, r.stdout)

    def test_an_inline_env_only_slack_key_says_what_the_job_still_sends(self):
        local = self.repo / ".tempo" / "config.local.yaml"
        repo = str(self.repo)
        where = f"put it in {repo}/.tempo/config.local.yaml"
        self.write("pushover: {user_key: uQA, app_token: aQA}\n")

        def line(key, name, tail):
            return (f"WARN: notify.slack.{key} comes from ${{env:{name}}}, which the scheduled job does not have: "
                    f"reminders and digests for {repo} {tail}; {where}")

        def check(body, expect, env=None, extra=()):
            local.write_text("notify:\n  slack:\n" + "".join(f"    {k}\n" for k in body))
            for r in self.runs_env(env or {}):
                self.assertEqual(r.returncode, 0, r.stderr)
                got = [x for x in r.stdout.splitlines() if x.startswith("WARN: notify.slack.") and "which is not set" not in x]
                self.assertEqual(got, expect)
                for bad in ("is not read", "reminders will skip", "C0QA", "xoxb-L", "https://h/M"):
                    self.assertNotIn(bad, r.stdout)
                for x in extra:
                    self.assertIn(x, r.stdout)
        ch = 'channel: "${env:TEMPO_SLACK_CHANNEL}"'
        send_nothing = "send nothing to Slack"
        check(["bot_token: xoxb-L", ch], [line("channel", "TEMPO_SLACK_CHANNEL", send_nothing)], {"TEMPO_SLACK_CHANNEL": "C0QA"})
        check(["bot_token: xoxb-L", ch], [line("channel", "TEMPO_SLACK_CHANNEL", send_nothing)],
              extra=["which is not set"])
        check(["webhook_url: https://h/M", 'mention: "${env:QA_MENTION}"'],
              [line("mention", "QA_MENTION", "still reach Slack without it")])
        check(['webhook_url: "${env:QA_HOOK}"'], [line("webhook_url", "QA_HOOK", send_nothing)], {"QA_HOOK": "https://h/M"})
        check(["enabled: false", 'webhook_url: "${env:QA_HOOK}"'], [], {"QA_HOOK": "https://h/M"})
        self.write("pushover: {user_key: uQA, app_token: aQA}\nslack_destinations:\n  acme: {webhook_url: https://h/A}\n")
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnotify:\n  slack: {destination: acme}\n")
        check(['mention: "${env:QA_MENTION}"'], [])  # a named destination: its own lines cover it

    def test_warnings_stay_when_the_env_variable_is_unset(self):
        self.write("slack_destinations:\n  beta: {webhook_url: \"${env:QA_HOOK_B}\"}\n  ws: {webhook_url: https://h/W}\n")
        for r in self.runs():  # no repo names either: both are reported
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("WARN: Slack destination 'beta': webhook_url comes from ${env:QA_HOOK_B}", r.stdout)
            self.assertIn("WARN: Slack destination 'ws' in ", r.stdout)
            self.assertIn("WARN: Slack destination 'beta' in ", r.stdout)
        # the repo names beta: the unset variable does not hide that, so only ws is unreferenced
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnotify:\n  slack: {destination: beta}\n")
        for r in self.runs():
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("WARN: Slack destination 'beta': webhook_url comes from ${env:QA_HOOK_B}", r.stdout)
            self.assertEqual([x.split("'")[1] for x in self.lines(r) if "is named by no repo" in x], ["ws"])

    def test_an_unreadable_repo_does_not_silence_the_other_warnings(self):
        bad = self.project("bad")
        (bad / ".tempo" / "config.yaml").write_text("version: 1\ncolour: red\n")
        sub = bad / ".tempo" / "T-X"
        sub.mkdir()
        self.register("tx", sub)
        nf = str(self.notify_file)
        tail = (f"WARN: the notify settings of 1 repo(s) TEMPO knows could not be read ({bad}): a destination listed above "
                f"may be named there; tempo_config.py --repo {bad} check says why")

        def unref(name):
            return (f"WARN: Slack destination '{name}' in {nf} is named by no repo TEMPO knows, so nothing is sent to it. "
                    "To use it, add to the repo's .tempo/config.yaml: notify: {slack: {destination: " + name + "}}")

        def warns(r):
            return [x for x in r.stdout.splitlines() if x.startswith("WARN: Slack destination '") or "could not be read" in x]
        self.write("slack:\n  webhook_url: https://h/L\n")  # the upgrade case: only the legacy block
        for r in self.runs():
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(warns(r), [unref("default"), tail])
        self.write("slack_destinations:\n  acme: {webhook_url: https://h/A}\n  ws: {webhook_url: https://h/W}\n")
        self.register("ta", self.project("pa", "acme"))
        for r in self.runs():
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(warns(r), [unref("ws"), tail])
        # every destination named by a readable repo: neither line
        self.write("slack_destinations:\n  acme: {webhook_url: https://h/A}\n")
        for r in self.runs():
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(warns(r), [])

    def test_a_mistyped_destination_in_the_repo_is_reported(self):
        self.write("slack_destinations:\n  acme: {webhook_url: https://h/A}\n")
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnotify:\n  slack: {destination: acmee}\n")
        for r in self.runs():
            self.assertEqual(r.returncode, 0, r.stderr)
            (line,) = [x for x in r.stdout.splitlines() if "no Slack destination 'acmee'" in x]
            self.assertTrue(line.startswith("WARN: "), line)
            self.assertIn("nothing is sent to Slack", line)
            self.assertEqual(r.stdout.count(line), 1)
            self.assertNotIn("https://h/A", r.stdout)

    def test_known_repos_share_one_settings_call_per_repo_root(self):
        self.write("slack_destinations:\n  acme: {webhook_url: https://h/A}\n")
        p = self.project("pa", "acme")
        for i in range(3):
            sub = p / ".tempo" / f"T-{i}"
            sub.mkdir()
            self.register(f"t{i}", sub)
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(I, "repo_here", return_value=str(self.repo)), \
                mock.patch.object(I.tempo_procs, "HOME_CACHE", self.cache), \
                mock.patch.object(I.tempo_procs, "cfg", wraps=I.tempo_procs.cfg) as cfg:
            I.destination_warnings()
        settings_calls = [c for c in cfg.call_args_list if c.args[1] == "notify-settings"]
        self.assertEqual(len(settings_calls), 2)  # the current repo and pa

    def test_no_destination_warning_without_destinations(self):
        cases = {"broken": "slack_destinations: [\n", "empty": "pushover: {user_key: u, app_token: a}\n", "missing": None}
        for name, text in cases.items():
            if text is None:
                self.notify_file.unlink(missing_ok=True)
            else:
                self.write(text)
            for r in self.runs():
                self.assertEqual(r.returncode, 0, (name, r.stderr))
                self.assertEqual(self.lines(r), [], name)
                self.assertNotIn("Traceback", r.stdout + r.stderr)


class Systemd(Base):
    def units(self):
        d = self.home / ".config" / "systemd" / "user"
        return d / "tempo-notify.service", d / "tempo-notify.timer"

    def test_units_and_commands_with_stub_systemctl(self):
        r = self.cli("install", "--scheduler", "systemd", "--every", "9", env={"TEMPO_CACHE": str(self.cache)})
        self.assertEqual(r.returncode, 0, r.stderr)
        svc, tim = self.units()
        self.assertTrue(svc.exists() and tim.exists() and self.shim().exists())
        self.assertEqual([c for c in self.called() if c.startswith("systemctl")],
                         ["systemctl --user daemon-reload", "systemctl --user enable --now tempo-notify.timer"])
        self.assertIn('run "loginctl enable-linger', r.stdout)
        text = tim.read_text()
        self.assertIn("OnUnitActiveSec=9min", text)
        self.assertIn("OnBootSec=1min", text)
        env = "\n".join(x for x in svc.read_text().splitlines() if x.startswith("Environment="))
        self.assertIn(f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{os.getuid()}/bus", env)
        self.assertIn("PATH=", env)
        self.assertIn(f"HOME={self.home}", env)
        self.assertIn(f"TEMPO_CACHE={self.cache}", env)
        u = self.cli("uninstall", "--scheduler", "systemd")
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertFalse(svc.exists() or tim.exists())
        self.assertIn("systemctl --user disable --now tempo-notify.timer", self.called())
        self.assertEqual(self.called()[-1], "systemctl --user daemon-reload")

    def test_units_parse_and_execstart_splits_back(self):
        self.assertEqual(self.cli("install", "--scheduler", "systemd").returncode, 0)
        svc, tim = self.units()
        sections = {}
        cur = None
        for line in svc.read_text().splitlines() + [""] + tim.read_text().splitlines():
            if line.startswith("[") and line.endswith("]"):
                cur = sections.setdefault(line, [])
            elif "=" in line and cur is not None:
                cur.append(tuple(line.split("=", 1)))
        self.assertEqual(set(sections), {"[Unit]", "[Service]", "[Timer]", "[Install]"})
        keys = dict(sections["[Service]"])
        self.assertEqual(keys["Type"], "oneshot")
        self.assertEqual(shlex.split(keys["ExecStart"]), [sys.executable, str(self.shim())])
        timer = dict(sections["[Timer]"])
        self.assertEqual(timer["Unit"], "tempo-notify.service")
        self.assertEqual(dict(sections["[Install]"])["WantedBy"], "timers.target")
        for k, v in sections["[Service]"]:
            if k == "Environment":
                self.assertTrue(v.startswith('"') and v.endswith('"') and "=" in shlex.split(v)[0], v)

    def test_a_default_run_without_systemctl_falls_back_to_cron(self):
        (self.bin / "systemctl").unlink()
        (self.bin / "cat").symlink_to(shutil.which("cat"))  # the crontab stub needs it
        self.env["PATH"] = str(self.bin)  # no `systemctl` anywhere, not even the system's
        self.assertIsNone(shutil.which("systemctl", path=self.env["PATH"]))
        with mock.patch.object(I, "host", return_value="linux"), mock.patch.dict(os.environ, self.env, clear=True), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = I.main(["install"])
        self.assertEqual(code, 0)
        self.assertIn("# tempo-notify", self.crontab.read_text())
        self.assertFalse(self.units()[0].exists())


class Cron(Base):
    def test_adds_and_removes_only_its_line(self):
        self.crontab.write_text("MAILTO=me\n0 3 * * * /usr/bin/backup\n")
        r = self.cli("install", "--scheduler", "cron", "--every", "5")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = self.crontab.read_text().splitlines()
        self.assertEqual(lines[:2], ["MAILTO=me", "0 3 * * * /usr/bin/backup"])
        self.assertEqual(len([x for x in lines if x.endswith("# tempo-notify")]), 1)
        self.assertEqual(len(lines), 3)
        self.assertEqual(self.cli("install", "--scheduler", "cron", "--every", "10").returncode, 0)  # replaces, not adds
        lines = self.crontab.read_text().splitlines()
        self.assertEqual(len([x for x in lines if "tempo-notify" in x]), 1)
        self.assertEqual(len(lines), 3)
        u = self.cli("uninstall", "--scheduler", "cron")
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertEqual(self.crontab.read_text().splitlines(), ["MAILTO=me", "0 3 * * * /usr/bin/backup"])
        self.assertFalse(self.shim().exists())

    def test_line_has_five_time_fields_and_splits_back(self):
        self.assertEqual(self.cli("install", "--scheduler", "cron", "--every", "5",
                                  env={"TEMPO_NOTIFY_FILE": "/tmp/a b/notify.yaml"}).returncode, 0)
        (line,) = [x for x in self.crontab.read_text().splitlines() if "tempo-notify" in x]
        fields = line.split(None, 5)
        self.assertEqual(fields[:5], ["*/5", "*", "*", "*", "*"])
        words = shlex.split(fields[5], comments=True)
        self.assertEqual(words[0], "env")
        assigns = dict(w.split("=", 1) for w in words[1:-2])
        self.assertEqual(words[-2:], [sys.executable, str(self.shim())])
        self.assertEqual(assigns["HOME"], str(self.home))
        self.assertEqual(assigns["DBUS_SESSION_BUS_ADDRESS"], f"unix:path=/run/user/{os.getuid()}/bus")
        self.assertEqual(assigns["TEMPO_NOTIFY_FILE"], "/tmp/a b/notify.yaml")
        self.assertIn(str(self.bin), assigns["PATH"].split(":"))
        self.assertTrue(line.endswith("# tempo-notify"))

    def test_no_crontab_yet_is_an_empty_one(self):
        self.assertFalse(self.crontab.exists())
        self.assertEqual(self.cli("install", "--scheduler", "cron").returncode, 0)
        self.assertEqual(len(self.crontab.read_text().splitlines()), 1)

    def test_a_failing_crontab_read_is_never_an_empty_crontab(self):
        self.crontab.write_text("0 3 * * * /usr/bin/backup\n")
        before = self.crontab.read_text()
        for code in (1, 127):
            script(self.bin / "crontab", f'if [ "$1" = "-l" ]; then echo "boom" >&2; exit {code}; fi\ncat > "{self.crontab}"\n')
            for args in (("install", "--scheduler", "cron"), ("uninstall", "--scheduler", "cron")):
                r = self.cli(*args)
                self.assertEqual(r.returncode, 1, (code, args, r.stdout))
                self.assertIn("crontab", r.stdout)
                self.assertEqual(self.crontab.read_text(), before)
            self.assertFalse(self.shim().exists())

    def test_uninstall_without_a_crontab_command_is_no_failure(self):
        self.assertEqual(self.cli("install", "--scheduler", "systemd").returncode, 0)
        (self.bin / "crontab").unlink()
        self.env["PATH"] = str(self.bin)  # no `crontab` anywhere, not even the system's
        with mock.patch.object(I, "host", return_value="linux"), mock.patch.dict(os.environ, self.env, clear=True), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = I.main(["uninstall"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertNotIn("crontab", out.getvalue())
        self.assertFalse(any(p.exists() for p in (self.home / ".config" / "systemd" / "user").glob("tempo-notify.*")))
        self.assertFalse(self.shim().exists())
        self.assertEqual(self.cli("uninstall", "--scheduler", "cron").returncode, 1)  # asked for cron: the error shows

    def test_a_refused_crontab_write_fails_the_uninstall(self):
        self.assertEqual(self.cli("install", "--scheduler", "cron").returncode, 0)
        line = self.crontab.read_text()
        script(self.bin / "crontab", f'if [ "$1" = "-l" ]; then cat "{self.crontab}"; else echo "denied" >&2; exit 1; fi\n')
        u = self.cli("uninstall", "--scheduler", "cron")
        self.assertEqual(u.returncode, 1)
        self.assertIn("cannot change the crontab: crontab - failed (exit 1): denied; it was left alone", u.stdout)
        self.assertNotIn("removed the crontab line", u.stdout)
        self.assertTrue(self.shim().exists())
        self.assertEqual(self.crontab.read_text(), line)

    def test_status_and_bare_uninstall_see_a_cron_job_on_macos(self):
        self.assertEqual(self.cli("install", "--scheduler", "cron").returncode, 0)
        with mock.patch.object(I, "host", return_value="darwin"), mock.patch.dict(os.environ, self.env, clear=True):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(I.main(["status"]), 0)
            self.assertIn("installed: yes", out.getvalue())
            self.assertIn("scheduler: cron", out.getvalue())
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(I.main(["uninstall"]), 0)
        self.assertNotIn("tempo-notify", self.crontab.read_text())
        self.assertNotIn("kept", out.getvalue())
        self.assertFalse(self.shim().exists())

    def test_an_interval_cron_cannot_express_is_refused(self):
        msg = ("cron cannot tick every {n} min exactly; use one of 1 2 3 4 5 6 10 12 15 20 30 60 120 180 240 360 480 720 1440")
        for n in ("90", "45", "7", "1441"):
            r = self.cli("install", "--scheduler", "cron", "--every", n)
            self.assertEqual(r.returncode, 1, n)
            self.assertIn(msg.format(n=n), r.stdout)
        self.notify_file.write_text("tick_minutes: 45\n")
        self.notify_file.chmod(0o600)
        r = self.cli("install", "--scheduler", "cron")
        self.assertEqual(r.returncode, 1)
        self.assertIn(msg.format(n="45"), r.stdout)
        self.assertFalse(self.crontab.exists() or self.cache.exists())  # no crontab write, no shim, no runner record
        # launchd keeps any whole minute
        self.assertEqual(self.cli("install", "--scheduler", "launchd", "--every", "45", "--dry-run").returncode, 0)
        for n, when in (("15", "*/15 * * * *"), ("120", "0 */2 * * *"), ("1440", "0 0 * * *"), ("60", "0 */1 * * *"), ("1", "*/1 * * * *")):
            self.notify_file.write_text("desktop:\n  enabled: true\n")
            r = self.cli("install", "--scheduler", "cron", "--every", n)
            self.assertEqual(r.returncode, 0, r.stdout)
            (line,) = [x for x in self.crontab.read_text().splitlines() if "tempo-notify" in x]
            self.assertTrue(line.startswith(when + " env "), line)

    def test_dry_run_changes_nothing(self):
        r = self.cli("install", "--scheduler", "cron", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("# tempo-notify", r.stdout)
        self.assertFalse(self.crontab.exists() or self.shim().exists())


class Other(Base):
    WIN_PY, WIN_SCRIPT = r"C:\Python312\python.exe", r"C:\tempo\skills\orchestrator\scripts\tempo_notify.py"

    def refuse(self, *args, host="win32", python=None, script=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(I, "host", return_value=host), mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(I, "python_exe", return_value=python or sys.executable), \
                mock.patch.object(I, "SCRIPT", script or I.SCRIPT), \
                mock.patch.object(tempo_procs, "HOME_CACHE", self.cache), mock.patch.object(Path, "cwd", return_value=self.repo), \
                mock.patch("os.getcwd", return_value=str(self.repo)), redirect_stdout(out), redirect_stderr(err):
            code = N.main(["install", *args])
        return code, out.getvalue() + err.getvalue()

    def assert_nothing_written(self):
        self.assertFalse(self.cache.exists() and any((self.cache / "notify").rglob("*")))  # no shim, not even the runner record
        self.assertEqual(self.called(), [])

    def test_refuses_with_the_command_to_schedule(self):
        code, text = self.refuse("--every", "12", host="freebsd14")
        self.assertEqual(code, 1)
        m = re.search(r"^no supported scheduler here: run (.+) every 12 minutes with your system's scheduler$", text, re.M)
        self.assertTrue(m, text)
        words = shlex.split(m.group(1))
        self.assertEqual(words[0], sys.executable)
        self.assertEqual((os.path.basename(words[1]), words[2:]), ("tempo_notify.py", ["tick"]))
        self.assertTrue(os.path.isabs(words[1]) and os.path.isfile(words[1]), words[1])  # the notifier itself, not an unwritten shim
        self.assertNotIn("tick.py", text)
        self.assert_nothing_written()

    def test_windows_command_keeps_backslashes_and_has_no_quotes(self):
        code, text = self.refuse("--every", "12", python=self.WIN_PY, script=self.WIN_SCRIPT)
        self.assertEqual(code, 1)
        self.assertEqual(text.strip(), f"no supported scheduler here: run {self.WIN_PY} {self.WIN_SCRIPT} tick every 12 minutes "
                                       "with your system's scheduler")
        self.assertNotIn("'", text.replace("system's", ""))
        self.assertNotIn('"', text)
        self.assert_nothing_written()

    def test_windows_command_double_quotes_only_a_path_with_a_space(self):
        py = r"C:\Program Files\Python312\python.exe"
        code, text = self.refuse("--every", "12", python=py, script=self.WIN_SCRIPT)
        self.assertEqual(text.strip(), f'no supported scheduler here: run "{py}" {self.WIN_SCRIPT} tick every 12 minutes '
                                       "with your system's scheduler")
        self.assert_nothing_written()

    def test_posix_command_uses_shell_quoting_for_a_path_with_a_space(self):
        code, text = self.refuse("--every", "12", host="freebsd14", python="/opt/my py/bin/python3", script="/opt/t/tempo_notify.py")
        self.assertEqual(text.strip(), "no supported scheduler here: run '/opt/my py/bin/python3' /opt/t/tempo_notify.py tick every 12 "
                                       "minutes with your system's scheduler")
        self.assert_nothing_written()

    def test_refusal_names_tick_minutes_without_every(self):
        self.notify_file.write_text("tick_minutes: 15\n")
        self.notify_file.chmod(0o600)
        code, text = self.refuse()
        self.assertEqual(code, 1)
        self.assertIn("every 15 minutes with your system's scheduler", text)

    def test_an_abbreviated_dry_run_flag_is_not_a_dry_run(self):
        r = self.cli("install", "--scheduler", "cron", "--dry")
        self.assertEqual(r.returncode, 2)  # refused as an unknown flag: no half-dry run that writes the record
        self.assertFalse(self.cache.exists() or self.crontab.exists())

    def test_every_zero_is_refused(self):
        code, text = self.refuse("--every", "0")
        self.assertEqual(code, 1)
        self.assertIn("--every must be at least 1", text)
        self.assertFalse(self.cache.exists())


class Shim(Base):
    def run_shim(self):
        return subprocess.run([sys.executable, str(self.shim())], capture_output=True, text=True, env=self.env, cwd=self.tmp)

    def test_follows_the_runner_record(self):
        self.assertEqual(self.cli("install", "--scheduler", "cron").returncode, 0)
        v2 = self.tmp / "v2"
        shutil.copytree(SCRIPTS, v2, ignore=shutil.ignore_patterns("__pycache__"))
        r = subprocess.run([sys.executable, str(v2 / "tempo_notify.py"), "list"], capture_output=True, text=True, env=self.env,
                           cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads((self.cache / "notify" / "runner.json").read_text())
        self.assertEqual(rec["script"], str(v2 / "tempo_notify.py"))
        # the shim runs the record's script: a probe in place of the copy shows which script ran
        (v2 / "tempo_notify.py").write_text('import sys, os\nprint("ran", os.path.abspath(__file__), *sys.argv[1:])\n')
        p = self.run_shim()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"ran {v2 / 'tempo_notify.py'} tick", p.stdout)

    def test_falls_back_to_the_baked_path_then_logs_missing(self):
        self.assertEqual(self.cli("install", "--scheduler", "cron").returncode, 0)
        rec = self.cache / "notify" / "runner.json"
        rec.write_text(json.dumps({"script": "/gone/v1/tempo_notify.py", "python": "/gone/python"}))
        env = {**self.env, "TEMPO_NOTIFY": "0"}
        p = subprocess.run([sys.executable, str(self.shim())], capture_output=True, text=True, env=env, cwd=self.tmp)
        self.assertEqual(p.returncode, 0, p.stderr)  # the baked script ran (it exits 0 under TEMPO_NOTIFY=0 or prints)
        self.assertFalse((self.cache / "notify" / "tick.log").exists() and "missing" in (self.cache / "notify" / "tick.log").read_text())
        text = self.shim().read_text()
        baked = str(NOTIFY)
        self.assertIn(repr(baked), text)
        self.shim().write_text(text.replace(repr(baked), repr("/gone/baked/tempo_notify.py")))
        rec.write_text(json.dumps({"script": "/gone/v1/tempo_notify.py", "python": "/gone/python"}))
        p = self.run_shim()
        self.assertNotEqual(p.returncode, 0)
        log = (self.cache / "notify" / "tick.log").read_text()
        self.assertRegex(log, r"^\d{4}-\d\d-\d\d \d\d:\d\d runner: \S+ missing$")


class Waiting(Base):
    """While old files of a group the tick reads wait, the scheduled job stays with the older notifier."""

    def old_wait(self):
        path = self.cache / "notify" / "waits" / "abc.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")

    def runner(self):
        return self.cache / "notify" / "runner.json"

    def test_a_tick_writes_one_line_imports_nothing_and_exits_0(self):
        self.old_wait()
        r = self.cli("tick")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (line,) = (self.cache / "notify" / "tick.log").read_text().splitlines()
        self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d tick: NOT IMPORTED: notify, 1 old files: run .* db import-files$")
        self.assertTrue((self.cache / "notify" / "waits" / "abc.json").is_file())

    def test_the_runner_record_stays_with_the_older_notifier(self):
        self.old_wait()
        self.runner().write_text(json.dumps({"script": "/old/v1/tempo_notify.py", "python": "/old/python"}))
        self.cli("tick")
        self.assertEqual(json.loads(self.runner().read_text())["script"], "/old/v1/tempo_notify.py")

    def test_list_preview_and_dismiss_exit_4(self):
        self.old_wait()
        for args in (("list",), ("list", "--json"), ("preview", "T-QA"), ("dismiss", "T-QA")):
            with self.subTest(args=args):
                r = self.cli(*args)
                self.assertEqual((r.returncode, r.stdout), (4, ""), r.stderr)
                self.assertIn("NOT IMPORTED: notify, 1 old files", r.stderr)


class Secrets(Base):
    def test_no_secret_in_job_files_or_output(self):
        self.notify_file.write_text("pushover:\n  user_key: uQA\n  app_token: aQA\nslack:\n  webhook_url: https://hooks.example/B0/QA\n")
        self.notify_file.chmod(0o600)
        env = {"TEMPO_PUSHOVER_APP_TOKEN": "aQA", "TEMPO_PUSHOVER_USER_KEY": "uQA", "TEMPO_SLACK_BOT_TOKEN": "xoxb-QA",
               "TEMPO_SLACK_WEBHOOK_URL": "https://hooks.example/B0/QA"}
        seen = []
        for args in (("install", "--scheduler", "launchd", "--dry-run"), ("install", "--scheduler", "launchd"),
                     ("install", "--scheduler", "systemd"), ("install", "--scheduler", "cron"),
                     ("status",), ("uninstall", "--scheduler", "cron"), ("install", "--scheduler", "systemd", "--dry-run"),
                     ("install", "--scheduler", "cron", "--dry-run")):
            r = self.cli(*args, env=env)
            seen += [r.stdout, r.stderr]
            if args[0] == "install" and "--dry-run" not in args and args[2] == "cron":
                seen.append(self.crontab.read_text())
        self.cli("install", "--scheduler", "launchd", env=env)
        self.cli("install", "--scheduler", "systemd", env=env)
        files = [p for p in self.home.rglob("*") if p.is_file()] + [p for p in self.cache.rglob("*") if p.is_file()]
        self.assertTrue(any(p.name == "tick.py" for p in files) and any(p.suffix == ".plist" for p in files))
        self.assertTrue(any(p.suffix == ".service" for p in files))
        for p in files:
            seen.append(p.read_text(errors="ignore"))
        seen.append(self.crontab.read_text() if self.crontab.exists() else "")
        for text in seen:
            for s in SECRETS:
                self.assertNotIn(s, text)
        for v in SECRET_VARS:
            for p in files:
                self.assertNotIn(v + "=", p.read_text(errors="ignore"))
            self.assertNotIn(v + "=", seen[-1])
        plists = [p for p in files if p.suffix == ".plist"]
        e = plistlib.loads(plists[0].read_bytes())["EnvironmentVariables"]
        self.assertFalse(set(SECRET_VARS) & set(e))


class Status(Base):
    def test_status_shows_failed_cancels(self):
        d = state_seed.seed_task(self.repo / ".tempo", "T-QA", tempo_state.new_state("T-QA", "FEATURE", "t", "main", "abc"))
        state_seed.seed_record("wait", str(d), {"task": "T-QA", "dir": str(d), "cancels": [
            {"seq": 2, "state": "failed", "reason": "HTTP 500"}, {"seq": 3, "state": "done"}]})
        r = self.cli("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("T-QA seq 2: cancel failed: HTTP 500 — acknowledge it in the Pushover app", r.stdout)
        self.assertNotIn("seq 3", r.stdout)
        self.assertIn("installed: no", r.stdout)


if __name__ == "__main__":
    unittest.main()
