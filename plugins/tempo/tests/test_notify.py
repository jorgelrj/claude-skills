"""Tests for tempo_notify.py: the wait ledger, text, queue, kinds, ladder, quiet hours, digest, receipts and the commands.

Run: python3 -m unittest discover -s <plugin>/tests -p test_notify.py
Nothing here reaches Pushover or Slack or shows a banner: every test points TEMPO_PUSHOVER_API and TEMPO_SLACK_API at
the local stand-in (tests/notify_standin.py), puts its recording `osascript` and `notify-send` stubs first on PATH, and
points TEMPO_CACHE and TEMPO_NOTIFY_FILE at its own temp folder. Most tests call the notifier in this process with its
settings faked; the Alert, TestCommand, Secrets and Runner tests run the CLI with the real config.
"""
import contextlib
import copy
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))
import _inproc  # noqa: E402
import notify_standin  # noqa: E402
import tempo_notify as N  # noqa: E402
import tempo_procs  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

STATE = SCRIPTS / "tempo_state.py"
NOTIFY = SCRIPTS / "tempo_notify.py"
STANDIN = HERE / "notify_standin.py"
REAL_SETTINGS_FOR = N.settings_for  # Base fakes it
NOW0 = "2026-12-18 10:00"
ESC = ("# Escalation: T-QA / ESC-1\nRaised by: x · From: y\n\n## 1 Question\n{q}\n\n## 2 Kind\nASK\n\n## 3 Context\n- c\n\n"
       "## 4 Options\n- (a) yes: go on\n- (b) no: stop\n\n## 5 Recommendation\na, because it is cheaper. Reply \"yes\" to accept.\n\n"
       "## 6 Answer\nNIL\n")
BASE = {
    "enabled": True, "tick_minutes": 5, "quiet_hours": None, "stale_after_days": 3, "desktop": {"enabled": True},
    "pushover": {"enabled": True, "user_key": "uQA", "app_token": "aQA", "priority": 0, "sound": None,
                 "emergency_after_minutes": None, "emergency_retry_seconds": 300, "emergency_expire_seconds": 3600},
    "slack": {"enabled": True, "webhook_url": None, "bot_token": None, "channel": None, "mention": None},
    "kinds": {"question": {"alert": True, "ladder": [15, 60, 240]}, "external": {"alert": True, "ladder": [240]},
              "pause": {"alert": False, "ladder": []}},
    "fleet": {"remote_statuses": ["BLOCKED", "STALLED", "FAILED"]},
}


def at(minutes, base=NOW0):
    t = dt.datetime.strptime(base, N.FMT) + dt.timedelta(minutes=minutes)
    return t.strftime(N.FMT)


def merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            merge(base[k], v)
        else:
            base[k] = v
    return base


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cls_tmp = Path(tempfile.mkdtemp(prefix="tempo-notify-cls-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._cls_tmp, True)
        cls._standin_log = cls._cls_tmp / "req.jsonl"
        cls._proc = subprocess.Popen([sys.executable, str(STANDIN), "--port", "0", "--log", str(cls._standin_log)],
                                     stdout=subprocess.PIPE, text=True)
        cls.addClassCleanup(cls._stop_cls)
        line = cls._proc.stdout.readline().strip()
        assert line.startswith("STANDIN READY "), line
        cls._base = f"http://127.0.0.1:{line.split()[-1]}"
        cls._git_tpl = cls._cls_tmp / "repo-tpl"
        cls._git_tpl.mkdir()
        subprocess.run(["git", "init", "-q", str(cls._git_tpl)], check=True)

    @classmethod
    def _stop_cls(cls):
        cls._proc.terminate()
        cls._proc.wait(5)
        cls._proc.stdout.close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-notify-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = self.tmp / "cache"
        state_seed.use(self, self.cache)
        self.repo = self.tmp / "repo"
        shutil.copytree(self._git_tpl, self.repo)
        self.bin, self.stubs, self.log = self.tmp / "bin", self.tmp / "stubs.jsonl", self._standin_log
        self.log.write_text("")
        notify_standin.write_stubs(str(self.bin), str(self.stubs))
        self.base = self._base
        self.mode("ok")
        self.notify_file = self.tmp / "notify.yaml"  # absent unless a test writes it
        env = {**os.environ, "TEMPO_CACHE": str(self.cache), "TEMPO_NOTIFY_FILE": str(self.notify_file),
               "TEMPO_PUSHOVER_API": self.base, "TEMPO_SLACK_API": self.base + "/api", "TEMPO_OWNER": "0",
               "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "TEMPO_LOCK_DIR": str(self.tmp / "locks"),
               "TMPDIR": str(self.tmp)}
        for k in ("TEMPO_NOTIFY", "TEMPO_NOTIFY_SYNC", "TEMPO_NOTIFY_NOW", "TEMPO_FLEET", "TEMPO_FLEET_NOTIFY", "CLAUDE_CONFIG_DIR",
                  "TEMPO_PUSHOVER_USER_KEY", "TEMPO_PUSHOVER_APP_TOKEN", "TEMPO_SLACK_WEBHOOK_URL", "TEMPO_SLACK_BOT_TOKEN",
                  "TEMPO_SLACK_CHANNEL"):
            env.pop(k, None)
        self.env = env  # what the notifier sees
        self.state_env = {**env, "TEMPO_NOTIFY": "0"}  # `tempo_state.py` never starts a notifier unless a test says so
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for k in ("TEMPO_NOTIFY", "TEMPO_NOTIFY_SYNC", "TEMPO_NOTIFY_NOW", "TEMPO_FLEET", "TEMPO_FLEET_NOTIFY", "CLAUDE_CONFIG_DIR",
                  "TEMPO_PUSHOVER_USER_KEY", "TEMPO_PUSHOVER_APP_TOKEN", "TEMPO_SLACK_WEBHOOK_URL", "TEMPO_SLACK_BOT_TOKEN",
                  "TEMPO_SLACK_CHANNEL"):
            os.environ.pop(k, None)  # a key another test module left in os.environ must not reach these tests
        for p in (mock.patch.object(tempo_procs, "HOME_CACHE", self.cache), mock.patch.object(N, "_AT", None),
                  mock.patch.dict(N._SETTINGS, clear=True), mock.patch.dict(N._REPOS, clear=True),
                  mock.patch.dict(N._GOOD, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.notify = copy.deepcopy(BASE)
        fake = mock.patch.object(N, "settings_for", lambda repo: {"notify": self.notify, "files": [], "warnings": [],
                                                                   "error": None, "project": str(repo)})
        fake.start()
        self.addCleanup(fake.stop)

    # ---- the stand-in and the stubs
    def mode(self, mode, only=None):
        import urllib.request
        urllib.request.urlopen(urllib.request.Request(self.base + "/_mode", json.dumps({"mode": mode, "only": only}).encode(),
                                                      {"Content-Type": "application/json"}), timeout=5).read()

    def reqs(self):
        return [json.loads(x) for x in self.log.read_text().splitlines() if x.strip()] if self.log.exists() else []

    def po(self, **form):
        """The Pushover messages sent so far whose form fields hold `form`."""
        return [r for r in self.reqs() if r["path"] == "/1/messages.json"
                and all(r["form"].get(k) == v for k, v in form.items())]

    def cancels(self):
        return [r for r in self.reqs() if "/cancel.json" in r["path"]]

    def banners(self):
        return [json.loads(x) for x in self.stubs.read_text().splitlines()] if self.stubs.exists() else []

    # ---- tasks
    def st(self, d, *args, now=None, code=0, **env):
        e = {**self.state_env, **env}
        if now:
            e["TEMPO_NOTIFY_NOW"] = now
        buf_out, buf_err = io.StringIO(), io.StringIO()
        rc = 0
        with mock.patch.dict(os.environ, e, clear=True), \
                mock.patch.object(tempo_procs, "HOME_CACHE", Path(e["TEMPO_CACHE"])), \
                contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            try:
                rc = tempo_state.main([args[0], str(d), *map(str, args[1:])])
                rc = 0 if rc is None else int(rc)
            except SystemExit as ex:
                if ex.code is None or ex.code == 0:
                    rc = 0
                elif isinstance(ex.code, int):
                    rc = ex.code
                else:
                    buf_err.write(str(ex.code) + "\n")
                    rc = 1
        self.assertEqual(rc, code, buf_out.getvalue() + buf_err.getvalue())
        return buf_out.getvalue()

    def task(self, name="T-QA", f="esc-1.md", since=NOW0, text=None, fleet=None, flow="FEATURE", extra=(), wait=True,
             repo=None):
        d = (repo or self.repo) / ".tempo" / name
        self.st(d, "init", "--task", name, "--flow", flow, "--title", "t", "--base-branch", "main", "--base-commit", "abc",
                *extra, **({"TEMPO_FLEET": fleet} if fleet else {}))
        if f:
            (d / f).write_text(text if text is not None else ESC.format(q="Should we do X?"))
        if wait:
            self.st(d, "wait", f, now=since)
        return d

    def state(self, d):
        return tempo_state.read(d)

    def ledger(self, d):
        return tempo_state.record("wait", str(Path(d).resolve()))

    def edit_ledger(self, d, fn):
        tempo_state.change_record("wait", str(Path(d).resolve()), fn)

    def digest_day(self, day):
        return {k.split("/", 1)[1]: v for k, v in tempo_state.records("digest", f"{day}/").items()}

    def held_rows(self):
        return list(tempo_state.records("held").values())

    def lease_of(self, d, seq):
        return f"hold:{tempo_procs.tag(Path(d).resolve())}:{seq}"

    def via(self, d, channel=None, step=None):
        return [(v["step"], v["channel"], v["result"]) for v in self.state(d).get("notified_via", [])
                if (channel is None or v["channel"] == channel) and (step is None or v["step"] == step)]

    # ---- the notifier in this process
    def at(self, ts):
        N._AT = ts

    def alert(self, d, seq=None, **kw):
        out = []
        N.cmd_alert(d, seq, say=out.append, **kw)
        return out

    def tick(self, ts):
        N._AT = ts
        out = []
        N.cmd_tick(say=out.append)
        return out

    def cli(self, *args, **env):
        e = {**self.env, **env}
        N._SETTINGS.clear()
        N._REPOS.clear()
        N._GOOD.clear()
        return _inproc.run_main(N.main, [*map(str, args)], env=e, cwd=self.repo,
                                patches=((tempo_procs, "HOME_CACHE", Path(e["TEMPO_CACHE"])),
                                         (N, "settings_for", REAL_SETTINGS_FOR),
                                         (N, "_AT", None)))

    def webhook(self):
        return f"{self.base}/hooks/T0/B0/QA"


class Alert(Base):
    def test_no_config_sends_one_desktop_banner(self):
        d = self.repo / ".tempo" / "T-QA"
        self.st(d, "init", "--task", "T-QA", "--flow", "FEATURE", "--title", "t", "--base-branch", "main", "--base-commit", "abc")
        (d / "esc-1.md").write_text(ESC.format(q="Should we do X?"))
        env = {k: v for k, v in self.env.items() if k != "TEMPO_NOTIFY"}
        r = subprocess.run([sys.executable, str(STATE), "wait", str(d), "esc-1.md"], capture_output=True, text=True,
                           env={**env, "TEMPO_NOTIFY_SYNC": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.splitlines()[-1].startswith("TEMPO WAITING: T-QA"))
        (call,) = self.banners()
        if sys.platform == "darwin":
            self.assertIn("display notification", call["argv"][2])
            self.assertIn('sound name "Glass"', call["argv"][2])
        else:
            self.assertEqual(call["argv"][0], "notify-send")
        self.assertEqual(self.via(d), [("alert", "desktop", "ok")])
        self.assertEqual(self.reqs(), [])

    def test_an_unreachable_channel_is_recorded_failed(self):
        self.notify_file.write_text("pushover:\n  user_key: uQA\n  app_token: aQA\n")
        d = self.task(wait=False)
        env = {k: v for k, v in self.env.items() if k != "TEMPO_NOTIFY"}
        env["TEMPO_PUSHOVER_API"] = "http://127.0.0.1:9"  # nothing listens on this port
        r = subprocess.run([sys.executable, str(STATE), "wait", str(d), "esc-1.md"], capture_output=True, text=True,
                           env={**env, "TEMPO_NOTIFY_SYNC": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        (po,) = self.via(d, "pushover")
        self.assertTrue(po[2].startswith("failed: no network"), po)
        self.assertEqual(self.via(d, "desktop"), [("alert", "desktop", "ok")])

    def test_a_broken_config_falls_back_to_the_desktop(self):
        self.notify_file.write_text("pushover:\n  nonsense_key: 1\n")
        d = self.task(wait=False)
        env = {k: v for k, v in self.env.items() if k != "TEMPO_NOTIFY"}
        r = subprocess.run([sys.executable, str(STATE), "wait", str(d), "esc-1.md"], capture_output=True, text=True,
                           env={**env, "TEMPO_NOTIFY_SYNC": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.splitlines()[-1].startswith("TEMPO WAITING:"))
        self.assertEqual(self.via(d, "desktop"), [("alert", "desktop", "ok")])
        (cf,) = self.via(d, "config")
        self.assertTrue(cf[2].startswith("failed: config:"), cf)
        self.assertEqual(self.reqs(), [])

    def test_a_fleet_task_logs_waiting_since_and_each_send(self):
        self.notify["slack"]["webhook_url"] = self.webhook()
        d = self.task(fleet="QA-1")
        self.alert(d)
        self.assertEqual(sorted(c for _, c, r in self.via(d) if r == "ok"), ["desktop", "pushover", "slack"])
        events = tempo_state.events(d)
        self.assertEqual(len([e for e in events if e.get("ev") == "notified"]), 3)
        log = (self.cache / "fleet" / "logs" / "QA-1.log").read_text().splitlines()
        self.assertEqual(len([l for l in log if "WAITING since 2026-12-18 10:00 (seq 1, question)" in l]), 1)
        self.assertEqual(len([l for l in log if "notified via " in l and " alert ok" in l]), 3)
        self.assertRegex(log[0], r"^\d{4}-\d\d-\d\d \d\d:\d\d WAITING since")

    def test_a_task_that_ended_sends_nothing_and_a_kind_without_alert_none(self):
        d = self.task()
        self.st(d, "wait", "--clear")
        self.assertIn("no longer waits", self.alert(d, 1)[0])
        self.assertEqual((self.reqs(), self.banners()), ([], []))

    def test_notify_disabled_and_kill_switch_send_nothing(self):
        d = self.task()
        self.notify["enabled"] = False
        self.assertEqual(self.alert(d), ["alert: notify.enabled is false"])
        self.notify["enabled"] = True
        with mock.patch.dict(os.environ, {"TEMPO_NOTIFY": "0"}):
            self.assertEqual(self.alert(d), [])
        self.assertEqual((self.reqs(), self.banners()), ([], []))


class Close(Base):
    def test_clear_cancels_the_receipt(self):
        self.notify["pushover"]["emergency_after_minutes"] = 30
        d = self.task()
        self.at(NOW0)
        self.alert(d)
        self.tick(at(31))
        self.assertEqual(self.ledger(d)["receipt"]["id"], "rcQA")
        self.st(d, "wait", "--clear")
        out = []
        N.cmd_close(d, 1, say=out.append)
        (c,) = self.cancels()
        self.assertEqual(c["path"], "/1/receipts/rcQA/cancel.json")
        self.assertEqual(self.ledger(d)["cancels"][0]["state"], "cancelled")
        self.assertIsNone(self.ledger(d)["receipt"])

    def test_a_late_close_leaves_the_newer_seq_alone(self):
        self.notify["pushover"]["emergency_after_minutes"] = 30
        d = self.task()
        self.at(NOW0)
        self.alert(d)
        self.tick(at(31))
        self.st(d, "wait", "--clear")
        (d / "esc-2.md").write_text(ESC.format(q="Second?"))
        self.st(d, "wait", "esc-2.md", now=at(40))
        self.at(at(40))
        self.alert(d)  # seq 2: the ledger resets, seq 1's receipt is cancelled on the way
        before = self.ledger(d)
        self.assertEqual(before["seq"], 2)
        sent = len(self.reqs())
        out = []
        N.cmd_close(d, 1, say=out.append)
        self.assertEqual(out[0], "close: seq 1 is past (ledger at 2)")
        after = self.ledger(d)
        self.assertEqual((after["seq"], after["steps"], after["receipt"]), (2, before["steps"], before["receipt"]))
        self.assertEqual(len(self.reqs()), sent)  # seq 1's receipt was cancelled already
        self.assertEqual(len(self.cancels()), 1)

    def test_an_alert_for_a_cleared_seq_sends_nothing(self):
        d = self.task()
        self.st(d, "wait", "--clear")
        (d / "esc-2.md").write_text(ESC.format(q="Second?"))
        self.st(d, "wait", "esc-2.md", now=at(5))
        out = self.alert(d, 1)
        self.assertIn("no longer waits on seq 1", out[0])
        self.assertEqual((self.reqs(), self.banners()), ([], []))
        self.tick(at(21))  # the reminder is for seq 2 only
        self.assertEqual([s for s, _, _ in self.via(d, "pushover", "alert")], ["alert"])  # seq 2's catch-up alert; seq 1 sent nothing
        self.assertEqual(len(self.po()), 1)


class Ledger(Base):
    def test_a_second_alert_for_the_same_seq_sends_nothing(self):
        d = self.task()
        self.alert(d)
        out = self.alert(d)
        self.assertIn("alert: pushover already sent for seq 1", out)
        self.assertEqual((len(self.po()), len(self.banners())), (1, 1))
        self.assertEqual(len(self.via(d)), 2)

    def test_two_concurrent_alerts_send_once(self):
        code = (
            "import json, os, sys, time\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "import tempo_notify as N\n"
            "n = json.loads(os.environ['T_NOTIFY'])\n"
            "N.settings_for = lambda repo: {'notify': n, 'files': [], 'warnings': [], 'error': None}\n"
            "while not os.path.exists(sys.argv[2]):\n    time.sleep(0.0005)\n"
            "N.cmd_alert(sys.argv[1], 1, say=lambda *a: None)\n")
        env = {**self.env, "T_NOTIFY": json.dumps(self.notify)}
        for i in range(4):
            d = self.task(f"T-R{i}")
            go = self.tmp / f"go{i}"
            procs = [subprocess.Popen([sys.executable, "-c", code, str(d), str(go)], env=env, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, text=True) for _ in range(2)]
            if i % 2:
                procs.reverse()  # both orders of arrival
            go.write_text("go")
            for p in procs:
                _, err = p.communicate(timeout=60)
                self.assertEqual(p.returncode, 0, err)
            self.assertEqual(len(self.po()), i + 1, f"round {i}")
        self.assertEqual(len(self.banners()), 4)
        for i in range(4):
            self.assertEqual(len(self.via(self.repo / ".tempo" / f"T-R{i}", "pushover")), 1)

    def test_a_stale_claim_is_taken_over(self):
        d = self.task()
        self.assertEqual(N.claim(d, 1, "T-QA", "alert", "pushover")[0], "go")  # a process claims and dies
        out = self.alert(d)
        self.assertIn("alert: pushover already claimed for seq 1", out)  # young: not free
        self.assertEqual(len(self.po()), 0)
        self.edit_ledger(d, lambda rec: rec["steps"]["alert"]["pushover"].update(at=time.time() - 300))
        out = self.alert(d)
        self.assertEqual(len(self.po()), 1, out)
        self.alert(d)
        self.assertEqual(len(self.po()), 1)  # once

    def test_a_new_task_at_a_reused_folder_gets_its_alert(self):
        d = self.task()
        self.alert(d)
        self.st(d, "wait", "--clear")
        (d / "esc-2.md").write_text(ESC.format(q="Second?"))
        self.st(d, "wait", "esc-2.md")
        self.alert(d)
        self.assertEqual(self.ledger(d)["seq"], 2)
        before = len(self.po())
        shutil.rmtree(d)  # the folder is cleared and a new task takes the path
        d = self.task()
        st = self.state(d)
        st["started"] = "2026-01-01 09:00"  # another task: another start (the minute may be the same in a test)
        state_seed.seed_task(d.parent, d.name, st)
        out = self.alert(d)
        self.assertEqual(len(self.po()), before + 1, out)
        led = self.ledger(d)
        self.assertEqual((led["seq"], led["owner"]), (1, {"task": "T-QA", "started": "2026-01-01 09:00"}))

    def test_an_old_ledger_without_owner_is_adopted_or_reset(self):
        d = self.task()
        self.alert(d)
        self.edit_ledger(d, lambda rec: rec.pop("owner") and None)  # written before owners existed
        self.assertIn("alert: pushover already sent for seq 1", self.alert(d))  # kept
        self.assertEqual(self.ledger(d)["owner"]["task"], "T-QA")
        def another(rec):
            del rec["owner"]
            rec["seq"] = 3  # higher than the state's wait_seq 1: it belongs to another task

        self.edit_ledger(d, another)
        before = len(self.po())
        self.alert(d)
        self.assertEqual(len(self.po()), before + 1)
        self.assertEqual(self.ledger(d)["seq"], 1)

    def test_a_stale_claim_is_taken_over_by_a_tick(self):
        d = self.task()
        N.claim(d, 1, "T-QA", "alert", "pushover")
        self.edit_ledger(d, lambda rec: rec["steps"]["alert"]["pushover"].update(at=time.time() - 300))
        self.tick(at(1))
        self.assertEqual(len(self.po()), 1)


class UnreadableLedger(Base):
    """A wait, digest or held record that cannot be read or is left behind: nothing is sent on it."""

    def tick_log(self):
        path = self.cache / "notify" / "tick.log"
        return path.read_text() if path.exists() else ""

    def old_file(self, d):
        path = self.cache / "notify" / "waits" / f"{tempo_procs.tag(Path(d).resolve())}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")

    def broken(self):
        d = self.task()
        self.at(NOW0)
        self.alert(d)
        state_seed.break_record("wait", str(d.resolve()))
        return d, len(self.po()), len(self.banners())

    def assert_nothing_more(self, po, banners):
        self.assertEqual((len(self.po()), len(self.banners())), (po, banners))

    def test_claim_sends_nothing(self):
        d, po, banners = self.broken()
        how, why = N.claim(d, 1, "T-QA", "alert", "pushover")
        self.assertEqual(how, "skip", why)
        self.assertIn("cannot tell", why)
        self.assertIn("cannot tell", self.tick_log())

    def test_alert_tick_and_hold_send_nothing(self):
        d, po, banners = self.broken()
        out = self.alert(d)
        self.assertIn("cannot tell", out[0])
        out = self.tick(at(16))
        self.assertTrue([x for x in out if x.startswith(f"skip {d}: ")], out)
        self.assertTrue(N.ensure_hold(d))
        self.assert_nothing_more(po, banners)

    def test_a_wait_left_behind_gets_no_alert(self):
        d = self.task()
        self.old_file(d)
        with self.assertRaises(tempo_state.NotImported):
            N.cmd_alert(d, say=lambda *_: None)
        self.assertEqual(N.claim(d, 1, "T-QA", "alert", "pushover")[0], "skip")
        self.assert_nothing_more(0, 0)

    def test_a_hold_looks_again_at_its_next_poll(self):
        d = self.task(fleet="QA-1")
        looks = [tempo_state.StoreError("busy"), None]
        real = tempo_state.record

        def record(kind, key):
            if kind == "wait" and looks:
                got = looks.pop(0)
                if got:
                    raise got
                self.st(d, "wait", "--clear")  # the next look finds no wait
            return real(kind, key)

        with mock.patch.object(tempo_state, "record", record), \
                mock.patch.dict(os.environ, {"TEMPO_NOTIFY_HOLD_POLL": "0.01"}):
            self.assertEqual(N.cmd_hold(d, 1), 0)
        self.assertEqual(looks, [])
        self.assert_nothing_more(0, 0)

    def test_list_names_the_task_whose_wait_cannot_be_read(self):
        d, _, _ = self.broken()
        out = []
        N.cmd_list(False, say=out.append)
        self.assertTrue([x for x in out if str(d) in x and "UNREADABLE" in x], out)
        self.assertNotIn("list: no open waits", out)

    def test_a_digest_record_that_cannot_be_read_sends_no_digest(self):
        self.notify["quiet_hours"] = {"start": "22:00", "end": "07:00"}
        d = self.task(since="2026-12-18 23:10")
        self.at("2026-12-18 23:10")
        self.alert(d)
        state_seed.seed_record("digest", "2026-12-19/pushover", {"state": "failed", "attempts": 1})
        state_seed.break_record("digest", "2026-12-19/pushover")
        self.tick("2026-12-19 07:05")
        self.assertEqual(self.po(title="TEMPO digest"), [])
        self.assertIn("cannot tell", self.tick_log())

    def test_a_refused_finish_is_tried_again(self):
        d = self.task()
        real, left = tempo_state.change_record, [3]

        def change_record(kind, key, fn, **kw):
            if kind == "wait" and self.po() and left[0]:
                left[0] -= 1
                raise tempo_state.StoreError("busy")
            return real(kind, key, fn, **kw)

        with mock.patch.object(tempo_state, "change_record", change_record), \
                mock.patch.object(N, "REPEAT_PAUSE", 0.01):
            self.alert(d)
        self.assertEqual(left, [0])
        self.assertEqual(self.ledger(d)["steps"]["alert"]["pushover"]["state"], "sent")
        self.assertEqual(len(self.po()), 1)

    def test_a_finish_refused_for_long_is_logged(self):
        d = self.task()
        real = tempo_state.change_record

        def change_record(kind, key, fn, **kw):
            if kind == "wait" and self.po():
                raise tempo_state.StoreError("busy")
            return real(kind, key, fn, **kw)

        with mock.patch.object(tempo_state, "change_record", change_record), \
                mock.patch.object(N, "REPEAT_PAUSE", 0.01), mock.patch.object(N, "REPEAT_FOR", 0.05):
            self.alert(d)
        self.assertIn("not recorded", self.tick_log())
        self.assertEqual(self.ledger(d)["steps"]["alert"]["pushover"]["state"], "sending")

    def test_a_claim_on_a_task_that_changed_reads_it_again(self):
        d = self.task()
        real, once = N.read_state, [True]

        def read(folder):
            st = real(folder)
            if once:
                once.clear()
                self.st(d, "set", "--next", "moved on")
            return st

        with mock.patch.object(N, "read_state", read):
            self.assertEqual(N.claim(d, 1, "T-QA", "alert", "pushover")[0], "go")


class HeldEvents(Base):
    def rec(self):
        return {"key": "QA-2", "cwd": str(self.repo), "fleet": {"notify": True}}

    def night(self):
        self.notify["quiet_hours"] = {"start": "22:00", "end": "07:00"}
        self.at("2026-12-18 23:30")

    def test_a_refused_store_keeps_the_banner(self):
        self.night()
        with mock.patch.object(tempo_state, "add_record", side_effect=tempo_state.StoreError("busy")):
            N.event(self.rec(), "STALLED", "no output for 30 min")
        self.assertEqual(len(self.banners()), 1)
        self.assertEqual(self.held_rows(), [])
        self.assertIn("QA-2", (self.cache / "notify" / "tick.log").read_text())

    def test_events_older_than_a_week_are_forgotten(self):
        state_seed.seed_record("held", None, {"at": "2026-12-01 10:00", "key": "K", "status": "FAILED", "text": "x",
                                              "repo": str(self.repo), "listed": []})
        self.night()
        N.event(self.rec(), "STALLED", "y")
        self.assertEqual([e["key"] for e in self.held_rows()], ["QA-2"])


class Emergency(Base):
    def setUp(self):
        super().setUp()
        self.notify["pushover"]["emergency_after_minutes"] = 30
        self.notify["pushover"]["emergency_retry_seconds"] = 10  # below the floor of 30: the floor applies
        self.d = self.task()
        self.at(NOW0)
        self.alert(self.d)

    def test_once_after_n_minutes_and_cancelled_on_clear(self):
        self.tick(at(29))
        self.assertEqual(len(self.po(priority="2")), 0)
        self.tick(at(31))
        self.tick(at(36))
        (m,) = self.po(priority="2")
        self.assertEqual((m["form"]["retry"], m["form"]["expire"]), ("30", "3600"))
        self.assertEqual(self.ledger(self.d)["receipt"]["id"], "rcQA")
        self.assertEqual(self.cancels(), [])
        self.st(self.d, "wait", "--clear")
        N.cmd_close(self.d, 1, say=lambda *_: None)
        (c,) = self.cancels()
        self.assertEqual(c["path"], "/1/receipts/rcQA/cancel.json")

    def test_a_new_seq_and_a_dismiss_cancel_it_too(self):
        self.tick(at(31))
        N.cmd_dismiss(str(self.d), say=lambda *_: None)
        self.assertEqual(len(self.cancels()), 1)

    def test_a_failed_cancel_is_retried(self):
        for i, (mode, label) in enumerate((("http-429", "429"), ("http-500", "500"))):
            with self.subTest(label):
                d = self.d if i == 0 else self.task(f"T-QA{i}")
                self.at(NOW0)
                self.alert(d)
                self.tick(at(31))
                self.st(d, "wait", "--clear")
                before = len(self.cancels())
                self.mode(mode, only="/1/receipts")
                self.tick(at(40))
                self.assertEqual(len(self.cancels()), before + 1)
                self.assertEqual(self.ledger(d)["cancels"][0]["state"], "pending")
                self.mode("ok")
                self.tick(at(45))
                self.assertEqual(len(self.cancels()), before + 2)
                self.assertEqual(self.ledger(d)["cancels"][0]["state"], "cancelled")
                self.tick(at(50))
                self.assertEqual(len(self.cancels()), before + 2)

    def test_an_expired_receipt_needs_no_cancel(self):
        self.tick(at(31))
        self.st(self.d, "wait", "--clear")
        self.edit_ledger(self.d, lambda rec: rec["receipt"].update(expire=1.0))
        self.tick(at(45))
        self.assertEqual(self.cancels(), [])
        self.assertEqual(self.ledger(self.d)["cancels"][0]["state"], "expired")

    def test_a_refused_cancel_is_final_and_listed(self):
        self.tick(at(31))
        self.st(self.d, "wait", "--clear")
        self.mode("pushover-4xx", only="/1/receipts")
        self.tick(at(40))
        self.tick(at(45))
        self.assertEqual(len(self.cancels()), 1)
        line = "T-QA seq 1: cancel failed: user key is invalid — acknowledge it in the Pushover app"
        self.assertEqual(N.failed_cancels(), [line])
        out = []
        N.cmd_list(False, say=out.append)
        self.assertIn(line, out)
        self.assertEqual(json.loads(self.cli("list", "--json", TEMPO_CACHE=str(self.cache)).stdout)["cancel_failed"], [line])


class Channels(Base):
    def test_each_combination_sends_to_exactly_the_active_channels(self):
        combos = {"pushover": (True, False, True), "slack": (False, True, True), "both": (True, True, True),
                  "none": (False, False, True), "no desktop": (True, False, False)}
        for name, (po, sl, dk) in combos.items():
            with self.subTest(name):
                self.log.unlink(missing_ok=True)
                self.stubs.unlink(missing_ok=True)
                self.notify = copy.deepcopy(BASE)
                self.notify["pushover"].update({"user_key": "uQA" if po else None, "app_token": "aQA" if po else None})
                self.notify["slack"]["webhook_url"] = self.webhook() if sl else None
                self.notify["desktop"]["enabled"] = dk
                out = []
                N.cmd_test(None, say=out.append)
                self.assertEqual(len(self.po()), int(po))
                self.assertEqual(len([r for r in self.reqs() if r["path"].startswith("/hooks")]), int(sl))
                self.assertEqual(len(self.banners()), int(dk))
                lines = [l for l in out if l.endswith(": OK")]
                self.assertEqual(len(lines), int(po) + int(sl) + int(dk), out)


class TestCommand(Base):
    def yaml(self, text):
        self.notify_file.write_text(text)
        self.notify_file.chmod(0o600)

    def test_one_line_per_channel_and_exit_code(self):
        self.name_default()
        self.yaml("pushover:\n  user_key: uQA\n  app_token: aQA\nslack:\n  bot_token: xoxb-QA\n  channel: U0QA\n")
        r = self.cli("test", "--repo", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = r.stdout.splitlines()
        for want in ("pushover: OK", "slack (bot, DM to U0QA, destination default): OK", "desktop: OK"):
            self.assertIn(want, lines)
        self.assertEqual(len(self.reqs()), 2)
        self.assertTrue(all(r_["form"]["title"] == "TEMPO notification test" for r_ in self.po()))
        self.mode("pushover-4xx")
        r = self.cli("test", "--repo", self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn("pushover: FAILED: user key is invalid", r.stdout)
        self.mode("slack-not-in-channel")
        r = self.cli("test", "--repo", self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn("slack (bot, DM to U0QA, destination default): FAILED: not_in_channel — invite the bot: /invite @<app>", r.stdout)

    def test_the_test_message_carries_the_configured_sound_and_priority(self):
        self.yaml("pushover:\n  user_key: uQA\n  app_token: aQA\n  sound: siren\n  priority: 1\n")
        r = self.cli("test", "--repo", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (m,) = self.po()
        self.assertEqual((m["form"]["sound"], m["form"]["priority"]), ("siren", "1"))

    def test_no_remote_channel_names_the_readme_section(self):
        r = self.cli("test", "--repo", self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('no Pushover or Slack channel is set: see the README section "Notifications"', r.stdout)
        self.assertIn("desktop: OK", r.stdout)
        self.assertEqual(self.reqs(), [])

    def name_default(self):
        """The legacy block of the user notify file reaches the repo as the destination `default`."""
        (self.repo / ".tempo").mkdir(exist_ok=True)
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnotify:\n  slack: {destination: default}\n")

    def test_prints_the_settings_warnings(self):
        self.name_default()
        self.yaml("slack:\n  webhook_url: " + self.webhook() + "\n  bot_token: xoxb-QA\n  channel: C0QA\n")
        self.notify_file.chmod(0o644)
        r = self.cli("test", "--repo", self.repo)
        out = r.stdout.splitlines()
        self.assertTrue(any(l.startswith("WARN: ") and "chmod 600" in l for l in out), out)
        self.assertIn("slack: both webhook_url and bot_token are set; the bot is used", out)
        self.assertTrue(any(l.startswith("read ") and "notify.yaml" in l for l in out), out)
        self.assertIn("slack (bot, channel C0QA, destination default): OK", out)


class Secrets(Base):
    SECRETS = ("aQA", "uQA", "xoxb-QA", "B0/QA")

    def test_no_secret_in_any_written_file_or_output(self):
        (self.repo / ".tempo").mkdir(exist_ok=True)  # the legacy Slack block reaches the repo as `default`
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnotify:\n  slack: {destination: default}\n")
        self.notify_file.write_text(f"pushover:\n  user_key: uQA\n  app_token: aQA\n  emergency_after_minutes: 30\n"
                                    f"slack:\n  webhook_url: {self.webhook()}\n")
        self.notify_file.chmod(0o600)
        seen = []
        d = self.task(wait=False)
        env = {k: v for k, v in self.env.items() if k != "TEMPO_NOTIFY"}
        r = subprocess.run([sys.executable, str(STATE), "wait", str(d), "esc-1.md"], capture_output=True, text=True,
                           env={**env, "TEMPO_NOTIFY_SYNC": "1", "TEMPO_NOTIFY_NOW": NOW0})
        seen += [r.stdout, r.stderr]
        for args in (("tick", "--at", at(31)), ("list",), ("preview", d), ("test",), ("dismiss", "T-QA")):
            r = self.cli(*args)
            seen += [r.stdout, r.stderr]
        # a webhook that cannot be reached, and one the server refuses: the errors name no secret
        self.notify_file.write_text("pushover:\n  user_key: uQA\n  app_token: aQA\n  emergency_after_minutes: 30\n"
                                    "slack:\n  webhook_url: http://127.0.0.1:9/hooks/T0/B0/QA\n")
        self.notify_file.chmod(0o600)
        env["TEMPO_PUSHOVER_API"] = "http://127.0.0.1:9"
        env["TEMPO_SLACK_API"] = "http://127.0.0.1:9/api"
        d2 = self.task("T-QB", wait=False)
        r = subprocess.run([sys.executable, str(STATE), "wait", str(d2), "esc-1.md"], capture_output=True, text=True,
                           env={**env, "TEMPO_NOTIFY_SYNC": "1"})
        seen += [r.stdout, r.stderr]
        r = subprocess.run([sys.executable, str(NOTIFY), "test", "--repo", str(self.repo)], capture_output=True,
                           text=True, env=env)
        seen += [r.stdout, r.stderr]
        files = [p for p in list(self.repo.rglob("*")) + list(self.cache.rglob("*")) if p.is_file() and ".git/" not in str(p)]
        self.assertTrue(any(p.name == "tempo.db" for p in files) and any("notify" in str(p) for p in files))
        for p in files:
            text = p.read_text(errors="ignore")
            for s in self.SECRETS:
                self.assertNotIn(s, text, str(p))
        for text in seen:
            for s in self.SECRETS:
                self.assertNotIn(s, text)

    def test_a_urllib_error_naming_the_webhook_is_redacted(self):
        self.notify["slack"]["webhook_url"] = "http://127.0.0.1:1/hooks/T0/B0/QA"
        out = []
        N.cmd_test(None, say=out.append)
        text = "\n".join(out)
        self.assertIn("slack (webhook): FAILED", text)
        self.assertNotIn("B0/QA", text)


class Text(Base):
    def files(self, **files):
        d = self.tmp / "t"
        d.mkdir(exist_ok=True)
        for k, v in files.items():
            (d / k).write_text(v)
        return d

    def st_for(self, f, **kw):
        return {"task": "T-QA", "stage": "SPEC", "waiting": f, **kw}

    def test_esc_file_gives_question_options_recommendation_and_resume(self):
        d = self.files(**{"esc-1.md": ESC.format(q="Should we do X?")})
        title, text = N.alert_text(d, self.st_for("esc-1.md"), "question", "pushover", "3 waiting, oldest 2 h 10 min (PD-1)")
        self.assertEqual(title, "TEMPO T-QA: asks you")
        lines = text.splitlines()
        self.assertEqual(lines[0], f"TEMPO WAITING: T-QA SPEC {(d / 'esc-1.md').as_posix()}")
        self.assertEqual(lines[1:], ["Should we do X?", "- (a) yes: go on", "- (b) no: stop",
                                     'Recommendation: a, because it is cheaper. Reply "yes" to accept.',
                                     "/tempo:resume T-QA <answer>", "/tempo:resume T-QA yes",
                                     "3 waiting, oldest 2 h 10 min (PD-1)"])

    def test_no_recommendation_means_no_yes_line(self):
        d = self.files(**{"esc-1.md": ESC.format(q="Q?").replace("a, because it is cheaper. Reply \"yes\" to accept.", "")})
        _, text = N.alert_text(d, self.st_for("esc-1.md"), "question", "pushover", "")
        self.assertIn("/tempo:resume T-QA <answer>", text)
        self.assertNotIn("resume T-QA yes", text)
        self.assertNotIn("Recommendation", text)

    def test_desktop_keeps_the_recommendation_and_the_yes_line(self):
        d = self.files(**{"esc-1.md": ESC.format(q=" ".join(["word"] * 400))})
        queue = "3 waiting, oldest 2 h 0 min (T-QA2)"
        _, text = N.alert_text(d, self.st_for("esc-1.md"), "question", "desktop", queue)
        self.assertLessEqual(len(text), 240)
        lines = text.splitlines()
        self.assertIn("recommended: (a)", lines)
        self.assertEqual(lines[-3:], ["/tempo:resume T-QA <answer>", "/tempo:resume T-QA yes", queue])
        self.assertNotIn("TEMPO WAITING", text)
        self.assertNotIn("- (a)", text)  # no options on the desktop
        self.assertTrue(text.startswith("word"))

    def test_a_long_recommendation_is_cut_before_the_resume_lines(self):
        d = self.files(**{"esc-1.md": ESC.format(q="Q?").replace("a, because it is cheaper.", "x" * 1200)})
        queue = "2 waiting, oldest 2 h 0 min (T-QA2)"
        _, text = N.alert_text(d, self.st_for("esc-1.md"), "question", "pushover", queue)
        self.assertLessEqual(len(text), 1024)
        self.assertEqual(text.splitlines()[-3:], ["/tempo:resume T-QA <answer>", "/tempo:resume T-QA yes", queue])
        (rec,) = [l for l in text.splitlines() if l.startswith("Recommendation: ")]
        self.assertTrue(rec.endswith("…"))

    def test_pushover_cut_keeps_the_resume_line(self):
        q = " ".join(["word"] * 400)  # 2000 chars
        d = self.files(**{"esc-1.md": ESC.format(q=q)})
        queue = "2 waiting, oldest 2 h 0 min (T-QA2)"
        _, text = N.alert_text(d, self.st_for("esc-1.md"), "question", "pushover", queue)
        self.assertLessEqual(len(text), 1024)
        self.assertEqual(text.splitlines()[-3:], ["/tempo:resume T-QA <answer>", "/tempo:resume T-QA yes", queue])
        self.assertIn("…", text)
        self.assertIn("- (a) yes: go on", text)  # the options outlive the question
        self.assertIn("Recommendation: a, because", text)
        _, desk = N.alert_text(d, self.st_for("esc-1.md"), "question", "desktop", queue)
        self.assertLessEqual(len(desk), 240)
        self.assertIn("/tempo:resume T-QA <answer>", desk)

    def test_fallbacks_per_file(self):
        prs = [{"url": "https://github.com/o/r/pull/9", "main": False}, {"url": "https://github.com/o/r/pull/7", "main": True}]
        d = self.files(**{
            "explain.md": "# Explain: T-QA\n\n## 1 Already in the app\nx\n\n## 2 What we're building, and how\nFirst para.\nStill first.\n\nSecond para.\n\n## 3 Why\n- y\n",
            "plan.md": "# Plan\n\n## 6 Order\nno\n\n## 7 Open decisions\n- D-1: which?\n- D-2: when?\n\n## 8 Assumptions\n- z\n",
            "spec.md": "# Spec\n\n## 1 Assumptions and open decisions\n- Assumption: a\n- D-1: where?\n\n## 2 Terms\nt\n",
            "pr.md": "# PR\nbody\n",
            "criteria.md": "# Criteria: T-QA\n" + "c" * 400,
        })

        def text(f, **kw):
            return N.alert_text(d, self.st_for(f, **kw), "question", "pushover", "")[1]
        t = text("explain.md")
        self.assertIn("First para.\nStill first.", t)
        self.assertNotIn("Second para", t)
        self.assertNotIn("resume T-QA yes", t)
        self.assertIn("/tempo:resume T-QA <answer>", t)
        t = text("plan.md")
        self.assertIn("- D-1: which?\n- D-2: when?", t)
        self.assertNotIn("Assumptions", t)
        self.assertIn("- D-1: where?", text("spec.md"))
        self.assertNotIn("- Assumption", text("spec.md"))
        d2 = self.tmp / "t2"
        d2.mkdir()
        (d2 / "spec.md").write_text("# Spec\n\n## 1 Assumptions and open decisions\n- Assumption: a\n\n## 2 Terms\nt\n")
        self.assertIn("approve the Spec", N.alert_text(d2, self.st_for("spec.md"), "question", "pushover", "")[1])
        t = text("pr.md", prs=prs)
        self.assertIn("https://github.com/o/r/pull/7", t)
        self.assertNotIn("pull/9", t)
        t = text("criteria.md")
        self.assertIn("c" * 300, t)
        self.assertNotIn("c" * 301, t)
        self.assertNotIn("# Criteria", t)
        t = text("gone.md")
        self.assertEqual(t.splitlines(), [f"TEMPO WAITING: T-QA SPEC {(d / 'gone.md').as_posix()}", "/tempo:resume T-QA <answer>"])

    def test_a_workspace_parent_parked_at_a_merge_names_the_open_child_pr_and_its_next_line(self):
        d = self.files(**{"pr.md": "# PR\nbody\n"})
        r1, r2 = self.tmp / "r1", self.tmp / "r2"
        for folder, kid in ((r1, {"status": "DONE", "stage": "DONE",
                                  "prs": [{"url": "https://github.com/o/r1/pull/5", "state": "MERGED", "main": True}]}),
                            (r2, {"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md",
                                  "prs": [{"url": "https://github.com/o/r2/pull/8", "state": "OPEN", "main": True}]})):
            folder.mkdir()
            state_seed.seed_task(folder.parent, folder.name, kid)
        nxt = "CI-WAIT 6.8.1: o/r2#8 green and approved, waiting on merge; o/r1#5 merged"
        st = self.st_for("pr.md", flow="WORKSPACE", status="WAITING-ON-JORGE", stage="CI-WAIT", prs=[], next=nxt,
                         children={"r1": {"folder": str(r1)}, "r2": {"folder": str(r2)}})
        for channel in ("pushover", "desktop"):
            t = N.alert_text(d, st, "external", channel, "")[1]
            self.assertIn("https://github.com/o/r2/pull/8", t)
            self.assertIn(nxt, t)
            self.assertNotIn("r1/pull/5", t)

    def test_an_unreadable_file_is_the_waiting_line_alone(self):
        d = self.files(**{"esc-1.md": "x"})
        (d / "esc-1.md").write_bytes(b"\xff\xfe\x00bad")
        t = N.alert_text(d, self.st_for("esc-1.md"), "question", "pushover", "")[1]
        self.assertEqual(len(t.splitlines()), 2)


class Queue(Base):
    def test_counts_every_registered_wait_once(self):
        self.task("W-1", f=None, flow="WORKSPACE", wait=False)  # a parent with no wait of its own
        self.task("T-QA", since=at(-60, NOW0), extra=("--parent", "../W-1"))  # a child, counted once
        self.task("T-QA2", since=at(-120, NOW0))
        self.task("T-QA3", since=at(-30, NOW0))
        self.at(NOW0)
        N.cmd_dismiss("T-QA3", say=lambda *_: None)
        out = []
        N.cmd_list(False, say=out.append)
        self.assertEqual(len(out), 3, out)
        rows = {l.split("  ")[0]: l for l in out}
        self.assertTrue(rows["T-QA3"].endswith("dismissed"))
        self.assertTrue(rows["T-QA2"].startswith("T-QA2  question  4 h 0 min  esc-1.md") or "2 h 0 min" in rows["T-QA2"])
        d = self.repo / ".tempo" / "T-QA"
        o = []
        N.cmd_preview(str(d), say=o.append)
        self.assertRegex("\n".join(o).splitlines()[-1], r"^2 waiting, oldest \d+ h 0 min \(T-QA2\)$")
        rows = json.loads(self.cli("list", "--json", TEMPO_NOTIFY_NOW=NOW0).stdout)["waits"]
        self.assertEqual(sorted(r["task"] for r in rows), ["T-QA", "T-QA2", "T-QA3"])

    def test_the_queue_line_says_two_waiting_oldest_two_hours(self):
        self.task("T-QA", since=at(-60, NOW0))
        self.task("T-QA2", since=at(-120, NOW0))
        self.task("T-QA3", since=at(-30, NOW0))
        self.at(NOW0)
        N.cmd_dismiss("T-QA3", say=lambda *_: None)
        o = []
        N.cmd_preview(str(self.repo / ".tempo" / "T-QA"), say=o.append)
        self.assertEqual("\n".join(o).splitlines()[-1], "2 waiting, oldest 2 h 0 min (T-QA2)")


class Kinds(Base):
    def test_a_merge_wait_a_stacked_campaign_covers_sends_nothing(self):
        rec = {"state": "RUNNING", "settings": {"delivery": "stack"}, "plan": {},
               "nodes": {"K": {"task_dir": str(self.repo / ".tempo" / "T-QA")}}}
        state_seed.seed_record("campaign", "c", rec, cache=self.cache)
        d = self.task("T-QA", f="pr.md", text="# PR\n", fleet="K", wait=False)
        self.st(d, "set", "--stage", "SHIP")
        self.st(d, "set", "--pr", "https://github.com/o/r/pull/1", "--stage", "CI-WAIT")
        self.st(d, "wait", "pr.md", now=NOW0)
        self.at(NOW0)
        self.assertIn("alert: a campaign's stacked delivery covers this merge wait", self.alert(d))
        self.tick(at(300))
        self.assertEqual(self.reqs(), [])
        rec["state"] = "STOPPED"
        state_seed.seed_record("campaign", "c", rec, cache=self.cache)
        self.tick(at(301))
        self.assertTrue(self.reqs())

    def test_each_kind_has_its_wording_and_ladder(self):
        a = self.task("T-QA", wait=False)
        self.st(a, "wait", "esc-1.md", "--kind", "pause", now=NOW0)
        b = self.task("T-QAB", f="pr.md", text="# PR\n", wait=False)
        self.st(b, "set", "--stage", "SHIP")
        self.st(b, "set", "--pr", "https://github.com/o/r/pull/1", "--stage", "CI-WAIT")
        self.st(b, "wait", "pr.md", now=NOW0)
        self.assertEqual((self.state(a)["wait_kind"], self.state(b)["wait_kind"]), ("pause", "external"))
        self.at(NOW0)
        self.assertIn("alert: kind pause sends no alert", self.alert(a))
        self.alert(b)
        self.assertEqual([r["form"]["title"] for r in self.po()], ["TEMPO T-QAB: waits on a merge or someone else"])
        self.tick(at(16))
        self.assertEqual(len(self.po()), 1)  # no reminder for either: pause has none, external's first is at 240
        self.tick(at(241))
        (m,) = [r for r in self.po() if "waiting" in r["form"]["title"]]
        self.assertTrue(m["form"]["title"].startswith("TEMPO T-QAB: waits on a merge or someone else"))
        self.assertEqual(len(self.po()), 2)
        words = {k: N.alert_text(a, self.state(a), k, "pushover")[0] for k in N.KIND_WORDS}
        self.assertEqual(words, {"question": "TEMPO T-QA: asks you", "external": "TEMPO T-QA: waits on a merge or someone else",
                                 "pause": "TEMPO T-QA: is paused, as you asked"})

    def test_a_kind_with_alert_off_still_gets_its_ladder(self):
        self.notify["kinds"]["external"] = {"alert": False, "ladder": [240]}
        b = self.task("T-QAB", f="pr.md", text="# PR\n", since="2026-12-18 08:00", wait=False)
        self.st(b, "set", "--stage", "SHIP")
        self.st(b, "set", "--pr", "https://github.com/o/r/pull/1", "--stage", "CI-WAIT")
        self.st(b, "wait", "pr.md", now="2026-12-18 08:00")
        self.tick("2026-12-18 08:05")
        self.assertEqual(self.reqs(), [])  # alert off: no alert step, not even from the tick
        self.assertEqual(self.via(b), [])
        self.tick("2026-12-18 12:10")
        (m,) = self.po()
        self.assertIn("(waiting 4 h 10 min)", m["form"]["title"])
        self.assertEqual([s for s, _, r in self.via(b, "pushover") if r == "ok"], ["240"])


class OneBadTask(Base):
    """A task that cannot be read never stops what the notifier does for the others."""

    def test_a_child_that_cannot_be_read_is_skipped(self):
        good, bad = self.task("T-A", wait=False), self.task("T-B", wait=False)
        state_seed.break_state(bad)
        st = {"children": {"a": {"folder": str(bad)}, "b": {"folder": str(good)}}}
        self.assertEqual([f for f, _ in N.child_states(st)], [good])
        self.assertEqual(N.workspace_prs(st), "")

    def test_a_hold_looks_again_at_a_task_that_cannot_be_read(self):
        d = self.task()
        looks = [tempo_state.StoreError("busy"), {}]  # then it waits on nothing

        def read(folder):
            got = looks.pop(0)
            if isinstance(got, Exception):
                raise got
            return got

        with mock.patch.object(N, "read_state", read), mock.patch.dict(os.environ, {"TEMPO_NOTIFY_HOLD_POLL": "0.01"}):
            self.assertEqual(N.cmd_hold(d, 1), 0)
        self.assertEqual(looks, [])

    def test_one_wait_that_cannot_be_read_never_stops_the_others(self):
        a, b = self.task("T-QA"), self.task("T-QB")
        self.at(NOW0)
        self.alert(a)
        self.alert(b)
        real = N.peek

        def peek(d, st):
            if Path(d) == a:
                raise tempo_state.StoreError(f"{d}: cannot be read")
            return real(d, st)

        with mock.patch.object(N, "peek", peek):
            out = self.tick(at(16))
        self.assertIn(f"skip {a}: unreadable: {a}: cannot be read", out)
        self.assertEqual([s for s, _, _ in self.via(b, "pushover")], ["alert", "15"])


class Tick(Base):
    def test_ladder_steps_once_each_and_latest_after_a_sleep(self):
        d = self.task()
        self.at(NOW0)
        self.alert(d)
        counts = []
        for m in (14, 16, 16, 250, 255):
            self.tick(at(m))
            counts.append(len(self.po()))
        self.assertEqual(counts, [1, 2, 2, 3, 3])  # the alert, then the 15 step, then 240 (60 skipped), nothing more
        self.assertEqual([s for s, _, _ in self.via(d, "pushover")], ["alert", "15", "240"])

    def test_no_earlier_step_after_a_later_one(self):
        d = self.task()
        self.at(NOW0)
        self.alert(d)
        self.tick(at(70))
        self.tick(at(75))
        self.assertEqual([s for s, _, _ in self.via(d, "pushover")], ["alert", "60"])
        self.assertEqual(len(self.po()), 2)

    def test_reads_the_registry_not_a_claude_dir(self):
        self.notify_file.write_text("pushover:\n  user_key: uQA\n  app_token: aQA\n")
        a = self.task("T-QA")
        b = self.task("T-QB")
        shutil.rmtree(b)
        self.at(NOW0)
        self.alert(a)
        r = self.cli("tick", "--at", at(16), CLAUDE_CONFIG_DIR=str(self.tmp / "elsewhere"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"skip {b}: gone", r.stdout.splitlines())
        self.assertFalse(any(f"skip {b}" in l for l in self.cli("tick", "--at", at(17)).stdout.splitlines()))
        self.assertEqual(len(self.po()), 2)  # a's alert and its 15 reminder
        state_seed.break_state(self.repo / ".tempo" / "T-QA")
        r = self.cli("tick", "--at", at(300))
        self.assertEqual(r.returncode, 0)
        self.assertIn("unreadable", r.stdout)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "modes")
    def test_a_folder_that_may_not_be_entered_keeps_its_record(self):
        a = self.task("T-QA")
        b = self.task("T-QB")
        records = lambda: len(tempo_state.folders())  # noqa: E731
        a.chmod(0)
        self.addCleanup(a.chmod, 0o700)
        shutil.rmtree(b)
        self.at(NOW0)
        why = {e["dir"].name: e["why"] for e in N.scan(N.clock(), mark=True)}
        self.assertEqual(why, {"T-QA": "unreadable", "T-QB": "gone"})
        self.assertEqual(records(), 1)
        a.chmod(0o700)
        (found,) = N.scan(N.clock(), mark=True)
        self.assertEqual(found["st"]["task"], "T-QA")

    def test_a_gone_task_is_reported_once_and_dropped(self):
        a = self.task("T-QA")
        b = self.task("T-QB")
        c = self.task("T-QC")
        shutil.rmtree(b)
        state_seed.break_state(c)
        records = lambda: sorted(d.name for d in [*tempo_state.folders(), *tempo_state.prune(write=False)])  # noqa: E731
        self.assertEqual(len(records()), 3)
        out = self.tick(at(2))
        self.assertIn(f"skip {b}: gone", out)
        self.assertIn(f"skip {c}: unreadable", out)
        self.assertEqual(len(records()), 2)  # b's record is dropped, c's stays
        out = self.tick(at(3))
        self.assertNotIn(f"skip {b}: gone", out)
        self.assertIn(f"skip {c}: unreadable", out)
        self.assertEqual(len(records()), 2)
        self.assertTrue(a.exists())

    def test_a_retryable_failure_is_tried_again_three_times(self):
        d = self.task()
        self.mode("http-500")
        self.at(NOW0)
        self.alert(d)
        for _ in range(4):
            self.tick(at(1))
        self.assertEqual(len(self.po()), 3)
        results = [r for _, _, r in self.via(d, "pushover")]
        self.assertEqual(results, ["failed: server error 500"] * 3)
        self.mode("ok")
        self.tick(at(2))
        self.assertEqual(len(self.po()), 3)  # three attempts is all a step gets

    def test_a_final_failure_is_not_retried(self):
        d = self.task()
        self.mode("pushover-4xx")
        self.at(NOW0)
        self.alert(d)
        self.tick(at(1))
        self.tick(at(2))
        self.assertEqual(len(self.po()), 1)
        self.assertEqual(self.via(d, "pushover"), [("alert", "pushover", "failed: user key is invalid")])

    def test_a_wait_never_alerted_gets_its_alert_from_the_tick(self):
        d = self.task()  # its detached alert never ran
        self.tick(at(2))
        (m,) = self.po()
        self.assertEqual(m["form"]["title"], "TEMPO T-QA: asks you")  # no "(waiting" part
        self.assertEqual(self.via(d, "pushover"), [("alert", "pushover", "ok")])
        self.assertEqual(len(self.banners()), 1)
        self.tick(at(3))
        self.assertEqual((len(self.po()), len(self.banners())), (1, 1))

    def test_the_catch_up_alert_passes_the_ladder_step_due_with_it(self):
        d = self.task()
        self.tick(at(70))
        (m,) = self.po()
        self.assertNotIn("(waiting", m["form"]["title"])
        self.assertEqual([s for s, _, r in self.via(d, "pushover") if r == "ok"], ["alert"])
        self.tick(at(71))
        self.assertEqual(len(self.po()), 1)
        self.tick(at(250))
        self.assertEqual(len(self.po()), 2)
        self.assertEqual([s for s, _, r in self.via(d, "pushover") if r == "ok"], ["alert", "240"])

    def drop_since(self, d, events=False):
        st = self.state(d)
        st.pop("waiting_since"), st.pop("wait_kind")  # what an older plugin's `wait` leaves
        state_seed.seed_task(d.parent, d.name, st)
        if events:
            keep = tempo_state.events(d)
            state_seed.set_events(d, [e for e in keep if e.get("ev") != "wait"])

    def wait_event_time(self, d):
        e = [e for e in tempo_state.events(d) if e.get("ev") == "wait"][-1]
        return dt.datetime.fromisoformat(e["at"]).astimezone().replace(tzinfo=None)

    def test_a_wait_without_waiting_since_takes_its_wait_event(self):
        d = self.task()
        self.drop_since(d)
        t = self.wait_event_time(d)
        stamp = lambda m: (t + dt.timedelta(minutes=m)).strftime(N.FMT)  # noqa: E731
        self.tick(stamp(70))
        (m,) = self.po()
        self.assertNotIn("(waiting", m["form"]["title"])  # the catch-up alert
        self.assertEqual([s for s, _, r in self.via(d, "pushover") if r == "ok"], ["alert"])  # the 60 step passed
        self.assertNotIn("seen", self.ledger(d))  # the event told when the wait began
        rows = []
        N._AT = stamp(70)
        N.cmd_list(False, say=rows.append)
        self.assertEqual(rows, ["T-QA  question  1 h 10 min  esc-1.md"])

    def test_an_old_wait_without_waiting_since_is_stale_not_alerted(self):
        self.notify["quiet_hours"] = {"start": "22:00", "end": "07:00"}
        self.notify["slack"]["webhook_url"] = self.webhook()
        d = self.task()
        self.drop_since(d)
        old = dt.datetime(2026, 12, 14, 9, 0).astimezone().isoformat()
        lines = tempo_state.events(d)
        for e in lines:
            if e.get("ev") == "wait":
                e["at"] = old
        state_seed.set_events(d, lines)
        self.tick("2026-12-19 07:05")  # five days: stale (3), so no alert and no ladder step, but the digest says so
        (dg,) = self.po()
        self.assertEqual(dg["form"]["title"], "TEMPO digest")
        self.assertIn("stale:", dg["form"]["message"])
        self.assertIn("/tempo:notify dismiss T-QA", dg["form"]["message"])
        self.assertEqual(self.via(d), [])

    def test_a_wait_without_waiting_since_is_timed_from_the_first_tick(self):
        d = self.task()
        self.drop_since(d, events=True)
        st = self.state(d)
        rows = []
        N._AT = "2026-12-18 12:00"
        N.cmd_list(False, say=rows.append)
        self.assertEqual(rows, ["list: no open waits"])  # not seen yet
        self.tick("2026-12-18 12:00")
        self.assertEqual(self.ledger(d)["seen"], {"seq": 1, "at": "2026-12-18 12:00"})
        self.assertEqual(len(self.po()), 1)  # its alert, from the tick
        self.tick("2026-12-18 12:10")
        self.assertEqual(self.ledger(d)["seen"]["at"], "2026-12-18 12:00")  # recorded once per seq
        self.tick("2026-12-18 12:20")
        rows = []
        N._AT = "2026-12-18 12:30"
        N.cmd_list(False, say=rows.append)
        self.assertEqual(rows, ["T-QA  question  30 min  esc-1.md"])
        self.assertEqual([s for s, _, r in self.via(d, "pushover") if r == "ok"], ["alert", "15"])

    def test_a_retryable_ladder_or_emergency_step_is_tried_once_per_tick(self):
        self.notify["pushover"]["emergency_after_minutes"] = 20
        d = self.task()
        self.at(NOW0)
        self.alert(d)
        self.mode("http-500")
        base = len(self.po())
        counts = []
        for m in (21, 22, 23, 24):
            self.tick(at(m))
            counts.append(len(self.po()) - base)
        # step 15 and the emergency step: one POST each per tick, three attempts each, then none
        self.assertEqual(counts, [2, 4, 6, 6])

    def test_the_tick_log_gets_one_line_per_tick(self):
        d = self.task()
        self.tick(at(16))
        self.tick(at(17))
        lines = (self.cache / "notify" / "tick.log").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^\d{4}-\d\d-\d\d \d\d:\d\d tick: 1 waits, \d+ sent$")
        self.assertTrue(d.exists())


class Quiet(Base):
    def setUp(self):
        super().setUp()
        self.notify["quiet_hours"] = {"start": "22:00", "end": "07:00"}
        self.notify["slack"]["webhook_url"] = self.webhook()

    def two(self):
        self.a = self.task("T-QA", since="2026-12-18 23:10")
        self.b = self.task("T-QB", since="2026-12-18 23:10")
        self.at("2026-12-18 23:10")
        self.alert(self.a)
        self.alert(self.b)

    def hooks(self):
        return [r for r in self.reqs() if r["path"].startswith("/hooks")]

    def test_held_during_quiet_and_one_digest_after(self):
        self.two()
        self.assertEqual(self.reqs(), [])
        calls = self.banners()
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("sound name" not in c["argv"][-1] for c in calls) or sys.platform != "darwin")
        self.tick("2026-12-18 23:30")
        self.tick("2026-12-19 02:00")
        self.assertEqual(self.reqs(), [])
        self.mode("http-500", only="/hooks")
        self.tick("2026-12-19 07:05")
        (dg,) = self.po()
        self.assertEqual(dg["form"]["title"], "TEMPO digest")
        self.assertIn("2 waiting, oldest 7 h 55 min", dg["form"]["message"])
        self.assertIn("T-QA", dg["form"]["message"])
        self.assertIn("T-QB", dg["form"]["message"])
        self.assertIn("Should we do X?", dg["form"]["message"])
        self.assertIn("/tempo:resume T-QA <answer>", dg["form"]["message"])
        self.assertEqual(len(self.hooks()), 1)  # the webhook's digest failed with a 500
        self.mode("ok")
        self.tick("2026-12-19 07:10")
        self.tick("2026-12-19 09:30")
        self.assertEqual(len(self.po()), 1)  # Pushover got its digest at 07:05: not another, not a reminder
        self.assertEqual(len(self.hooks()), 2)
        self.assertEqual(self.via(self.a, "pushover", "240"), [("240", "pushover", "skipped: covered by the digest")])

    def test_digest_is_claimed_per_channel(self):
        self.two()
        self.mode("http-500", only="/hooks")
        self.tick("2026-12-19 07:05")
        day = self.digest_day("2026-12-19")
        key = f"slack:@{self.repo}"  # no named destination: the inline one is keyed by its project
        self.assertEqual((day["pushover"]["state"], day[key]["state"], day[key]["attempts"]), ("sent", "failed", 1))
        self.assertNotIn("slack", day)
        for m in ("07:10", "07:15", "07:20"):
            self.tick(f"2026-12-19 {m}")
        day = self.digest_day("2026-12-19")
        self.assertEqual(day[key]["attempts"], 3)  # at most three, then no more
        self.assertEqual(len(self.hooks()), 3)
        self.tick("2026-12-19 07:25")
        self.assertEqual(len(self.hooks()), 3)
        self.assertEqual(len(self.po()), 1)
        self.mode("ok")
        self.tick("2026-12-19 07:30")
        self.assertEqual(len(self.hooks()), 3)

    def test_a_final_digest_failure_is_recorded_and_not_retried(self):
        self.two()
        self.mode("pushover-4xx")
        self.tick("2026-12-19 07:05")
        self.tick("2026-12-19 07:10")
        self.assertEqual(len(self.po()), 1)
        self.assertIn("digest pushover: failed: user key is invalid", (self.cache / "notify" / "tick.log").read_text())

    def test_an_emergency_due_in_quiet_hours_is_held(self):
        self.notify["pushover"]["emergency_after_minutes"] = 30
        self.two()
        self.tick("2026-12-18 23:45")
        self.assertEqual(self.po(priority="2"), [])
        self.assertEqual(self.ledger(self.a)["steps"]["emergency"]["pushover"]["state"], "held")
        for ts in ("2026-12-19 07:05", "2026-12-19 07:10", "2026-12-19 12:00"):
            self.tick(ts)
        self.assertEqual(self.po(priority="2"), [])

    def test_the_digest_does_not_hold_an_emergency(self):
        self.notify["pushover"]["emergency_after_minutes"] = 30
        d = self.task("T-QA", since="2026-12-19 06:30")
        self.at("2026-12-19 06:30")
        self.alert(d)  # held: quiet hours
        self.tick("2026-12-19 07:00")
        self.assertEqual(len(self.po(priority="2")), 1)
        self.assertEqual([r["form"]["title"] for r in self.po(priority="0")], ["TEMPO digest"])

    def test_a_digest_goes_out_for_held_events_alone(self):
        rec = {"key": "QA-3", "cwd": str(self.repo), "fleet": {}}
        self.at("2026-12-18 23:30")
        N.event(rec, "STALLED", "worker QA-3 stalled")
        self.assertEqual(self.reqs(), [])
        self.tick("2026-12-19 07:05")
        (dg,) = self.po()
        for w in ("QA-3", "STALLED", "worker QA-3 stalled", "fleet, during quiet hours:"):
            self.assertIn(w, dg["form"]["message"])
        self.assertEqual(len(self.hooks()), 1)
        self.tick("2026-12-19 07:10")
        self.assertEqual((len(self.po()), len(self.hooks())), (1, 1))
        self.assertEqual(self.held_rows()[0]["listed"],
                         ["pushover", f"slack:@{self.repo}"])

    def test_the_digest_uses_the_first_repos_settings(self):
        repo2 = self.tmp / "repo2"
        repo2.mkdir()
        subprocess.run(["git", "init", "-q", str(repo2)], check=True)
        n2 = copy.deepcopy(self.notify)
        self.notify["pushover"]["sound"], n2["pushover"]["sound"] = "first", "second"
        by_repo = {str(self.repo.resolve()): self.notify, str(repo2.resolve()): n2}
        with mock.patch.object(N, "settings_for", lambda r: {"notify": by_repo[str(Path(r).resolve())], "files": [],
                                                              "warnings": [], "error": None}):
            for name, repo in (("T-QA", self.repo), ("T-QB", repo2)):
                d = self.task(name, since="2026-12-18 23:10", repo=repo)
                self.at("2026-12-18 23:10")
                self.alert(d)
            self.tick("2026-12-19 07:05")
            (dg,) = self.po()
            self.assertEqual((dg["form"]["title"], dg["form"]["sound"]), ("TEMPO digest", "first"))
            self.assertIn("T-QB", dg["form"]["message"])  # it lists the other repo's wait too
            self.tick("2026-12-19 07:10")
            self.assertEqual(len(self.po()), 1)

    def test_quiet_hours_across_a_day_without_waits_send_no_digest(self):
        self.tick("2026-12-19 07:05")
        self.assertEqual(self.reqs(), [])

    def test_a_tick_the_same_day_sends_no_second_digest(self):
        self.two()
        self.tick("2026-12-19 07:05")
        e = self.task("T-QC", since="2026-12-19 08:00")
        self.at("2026-12-19 08:00")
        self.alert(e)
        n = len(self.po())
        self.tick("2026-12-19 08:10")
        self.assertEqual(len(self.po()), n)

    def test_digest_lists_stale_apart_and_the_alert_outside_quiet_goes_out(self):
        self.two()
        old = self.task("T-OLD", since="2026-12-10 09:00")
        self.tick("2026-12-19 07:05")
        (dg,) = self.po()
        m = dg["form"]["message"]
        self.assertIn("stale:", m)
        self.assertIn("/tempo:notify dismiss T-OLD", m)
        self.assertTrue(old.exists())


class Session(Base):
    """A worker's question is held while a session watches it; `relay` or the hold timer alerts it."""

    def setUp(self):
        super().setUp()
        self.notify["session_hold_minutes"] = 10
        self.notify["slack"]["enabled"] = False
        extra = {"TEMPO_NOTIFY_HOLD_POLL": "0.1", "TEMPO_PUSHOVER_USER_KEY": "uQA", "TEMPO_PUSHOVER_APP_TOKEN": "aQA"}
        self.env.update(extra)
        p = mock.patch.dict(os.environ, extra)
        p.start()
        self.addCleanup(p.stop)
        self.spawned = []
        real = N.tempo_os.spawn

        def spawn(args, **kw):
            proc = real(args, **kw)
            self.spawned.append(proc)
            return proc
        p = mock.patch.object(N.tempo_os, "spawn", spawn)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._end_timers)  # before the folder goes

    def _end_timers(self):
        for proc in self.spawned:
            if proc.poll() is None:
                proc.kill()
            proc.wait(10)

    # ---- fixtures
    def now(self, ago=0):
        return (dt.datetime.now() - dt.timedelta(minutes=ago)).strftime(N.FMT)

    def worker(self, name="T-QA", key="K-1", since=None, repo=None, **kw):
        d = self.task(name, since=since or self.now(), fleet=key, repo=repo, **kw)
        self.record(key, d, repo=repo)
        return d

    def record(self, key, d, repo=None, **fields):
        repo = repo or self.repo
        rec = {"key": key, "repo": str(repo), "cwd": str(repo), "task_dir": str(d), "started_by": "S1",
               "repo_id": str(repo / ".git"), "status": "WAITING", **fields}
        state_seed.seed_record("fleet", key, rec, cache=self.cache)

    def watcher(self, rel="fleet/watcher.aa.bb.state", **fields):
        m = {"pid": os.getpid(), "beat": time.time(), "session": "S1", "repo_id": str(self.repo / ".git")}
        m.update(fields)
        side, _, name = rel.partition("/")
        side, middle = "campaign" if side == "campaigns" else side, name[len("watcher."):-len(".state")]
        state_seed.seed_record("watcher", f"{side}:{middle}" if middle else side,
                               {k: v for k, v in m.items() if v is not None}, cache=self.cache)
        key = f"{side}:{middle}" if middle else side  # a row of the store: `unlink` is its removal
        return types.SimpleNamespace(unlink=lambda: state_seed.drop_record("watcher", key, cache=self.cache))

    def campaign(self, d, key="K-1", repo=None, cid="camp-1", state="RUNNING", **node):
        state_seed.seed_record("campaign", cid, {"id": cid, "state": state, "repo": str(repo or self.repo),
                                                 "plan": {"nodes": [{"id": "A", "key": key}]},
                                                 "nodes": {"A": {"task_dir": str(d) if d else None, **node}}},
                               cache=self.cache)

    def held(self, d):
        return N.held(Path(d), self.state(d), self.notify, N.clock())

    def steps(self, d):
        return N.peek(Path(d), self.state(d)).get("steps", {})

    def until(self, check, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if check():
                return
            time.sleep(0.1)
        self.fail("timed out")

    def backdate(self, d, minutes):
        st = self.state(d)
        st["waiting_since"] = self.now(minutes)
        state_seed.seed_task(Path(d).parent, Path(d).name, st)

    # ---- held
    def test_watched_question_sends_nothing(self):
        self.watcher()
        d = self.worker()
        self.alert(d)
        self.assertEqual((self.po(), self.banners(), self.steps(d)), ([], [], {}))
        self.st(d, "wait", "--clear")
        self.tick(self.now(-20))
        self.assertEqual((self.po(), self.banners()), ([], []))

    def test_no_live_session_alerts_as_today(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        d = self.worker()
        other = str(self.tmp / "other" / ".git")
        cases = [None, {"pid": dead.pid}, {"beat": time.time() - 301}, {"session": None},
                 {"session": "S2", "repo_id": other}]
        for fields in cases:
            with self.subTest(fields=fields):
                if fields is not None:
                    self.watcher(**fields)
                self.assertFalse(self.held(d))
                state_seed.drop_record("watcher", "fleet:aa.bb", cache=self.cache)
        self.watcher(session="S2")  # another session, the same repo
        self.assertTrue(self.held(d))
        self.watcher(repo_id=other)  # the session that started it, in another repo
        self.assertTrue(self.held(d))
        state_seed.break_record("fleet", "K-1", cache=self.cache)
        self.assertFalse(self.held(d))
        state_seed.drop_record("fleet", "K-1", cache=self.cache)
        self.assertFalse(self.held(d))
        state_seed.break_record("watcher", "fleet:aa.bb", cache=self.cache)  # one that cannot be read holds nothing
        self.alert(d)
        self.assertEqual(len(self.po()), 1)
        self.assertEqual(self.spawned, [])

    def test_campaign_watcher_covers_its_nodes(self):
        d = self.worker()
        self.campaign(d)
        self.watcher()  # a campaign node is covered by a campaign watcher only
        self.assertFalse(self.held(d))
        for rel in ("campaigns/watcher.camp-1.state", "campaigns/watcher.state"):
            f = self.watcher(rel, session="S9", repo_id=None)
            self.assertTrue(self.held(d), rel)
            f.unlink()
        self.watcher("campaigns/watcher.camp-2.state")
        self.assertFalse(self.held(d))
        self.campaign(None)  # no task folder recorded on the node yet: the repo decides
        self.watcher("campaigns/watcher.camp-1.state")
        self.assertTrue(self.held(d))

    def test_a_campaign_watcher_that_cannot_be_read_counts_as_none(self):
        d = self.worker()
        self.campaign(d)
        self.watcher("campaigns/watcher.camp-1.state", session="S9", repo_id=None)
        self.watcher("campaigns/watcher.state", session="S9", repo_id=None)
        state_seed.break_record("watcher", "campaign", cache=self.cache)
        self.assertTrue(self.held(d))
        state_seed.break_record("watcher", "campaign:camp-1", cache=self.cache)
        self.assertFalse(self.held(d))

    def test_slice_questions_are_counted_and_held_at_every_level(self):
        self.watcher()
        top = self.worker(wait=False, flow="WORKSPACE")
        child = self.task("T-QA-a", fleet="K-1")
        split = self.task("T-QA-b", fleet="K-1", wait=False)
        slice_ = self.task("T-QA-b-s1", fleet="K-1", since=self.now(), repo=self.tmp / "other-repo")
        for parent, key, folder in ((split, "S-1", slice_), (top, "a", child), (top, "b", split)):
            st = self.state(parent)
            st.setdefault("children", {})[key] = {"folder": str(folder)}
            state_seed.seed_task(parent.parent, parent.name, st)
        self.assertEqual([f for f, _ in N.question_waits(top)], [child.resolve(), slice_.resolve()])
        self.assertTrue(self.held(slice_))

    def test_same_key_campaign_of_another_repo_is_ignored(self):
        other = self.tmp / "other"
        other.mkdir()
        d = self.worker()
        for node_dir in (None, other / ".tempo" / "T-QA"):
            with self.subTest(node_dir=node_dir):
                self.campaign(node_dir, repo=other)
                f = self.watcher("campaigns/watcher.camp-1.state")
                self.assertFalse(self.held(d))
                f.unlink()
                f = self.watcher()
                self.assertTrue(self.held(d))
                f.unlink()

    def test_an_old_handed_mark_does_not_count(self):
        d = self.worker()
        self.watcher(pid=None, beat=None, handed=time.time() - 9 * 60)
        self.assertTrue(self.held(d))
        self.watcher(pid=None, beat=None, handed=time.time() - 11 * 60)
        self.assertFalse(self.held(d))

    def test_other_kinds_and_plain_tasks_are_never_held(self):
        self.watcher()
        d = self.worker(wait=False)
        for kind in ("external", "pause"):
            self.st(d, "wait", "esc-1.md", "--kind", kind, now=self.now())
            self.assertFalse(self.held(d), kind)
        plain = self.task("T-PLAIN", since=self.now())
        self.assertFalse(self.held(plain))
        self.alert(plain)
        self.assertEqual(len(self.po()), 1)

    def test_held_wait_is_out_of_tick_digest_and_queue(self):
        self.notify["session_hold_minutes"] = 60
        self.notify["pushover"]["emergency_after_minutes"] = 1
        self.notify["quiet_hours"] = {"start": "00:00", "end": "00:01"}
        base = "2026-12-18 10:00"
        self.watcher()
        self.worker("T-HELD", since=base)
        self.task("T-OPEN", since=base)
        self.tick(at(30, base))
        self.assertTrue(self.po())
        for r in self.po():
            self.assertNotIn("T-HELD", r["form"]["title"] + r["form"]["message"])
            self.assertNotIn("2 waiting", r["form"]["message"])
        self.assertTrue(any("1 waiting" in r["form"]["message"] for r in self.po()))
        N._AT = at(30, base)
        out = []
        N.cmd_list(False, say=out.append)
        self.assertTrue(any(x.startswith("T-HELD") for x in out), out)

    # ---- relay
    def test_relay_sends_one_alert(self):
        self.watcher()
        d = self.worker()
        self.alert(d)
        self.assertEqual(self.po(), [])
        self.assertEqual(N.main(["relay", str(d / "esc-1.md")]), 0)
        self.assertEqual(self.spawned[0].wait(30), 0)  # the timer may have been the one to send
        self.assertEqual(len(self.po()), 1)
        self.assertEqual(N.main(["relay", str(d)]), 0)
        self.backdate(d, 11)
        self.alert(d)
        self.assertEqual(len(self.po()), 1)
        N._AT = None
        self.tick(self.now(-6))
        self.assertEqual(len(self.po()), 2)

    def test_relay_with_alert_off_frees_the_ladder(self):
        self.notify["kinds"]["question"]["alert"] = False
        self.watcher()
        d = self.worker(since=self.now(16))
        self.notify["session_hold_minutes"] = 60
        self.assertTrue(self.held(d))
        self.assertEqual(N.main(["relay", str(d)]), 0)
        self.assertEqual(self.po(), [])
        self.assertFalse(self.held(d))
        self.tick(self.now())
        self.assertEqual(len(self.po()), 1)

    def test_relay_refusals(self):
        r = self.cli("relay", self.tmp / "nope" / "esc-1.md")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("relay: no task folder", r.stdout)
        d = self.worker(wait=False)
        r = self.cli("relay", d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("waits on nothing", r.stdout)
        self.assertEqual(self.po(), [])

    def test_failed_relay_send_is_retried(self):
        self.watcher()
        d = self.worker()
        self.mode("http-500")
        N.main(["relay", str(d)])
        self.assertFalse(self.held(d))
        self.mode("ok")
        n = len(self.po())
        self.tick(self.now(-1))
        self.assertEqual(len(self.po()), n + 1)

    # ---- the hold timer
    def test_hold_timer_alerts_at_the_limit(self):
        self.watcher()
        d = self.worker()
        N.cmd_alert(d, say=lambda *_: None)
        self.assertEqual(len(self.spawned), 1)
        time.sleep(0.5)
        self.assertEqual(self.po(), [])
        self.backdate(d, 11)
        self.until(lambda: self.po())
        self.assertEqual(self.spawned[0].wait(30), 0)
        self.assertEqual(len(self.po()), 1)

    def test_hold_timer_alerts_when_the_watcher_stops(self):
        f = self.watcher()
        d = self.worker()
        N.cmd_alert(d, say=lambda *_: None)
        time.sleep(0.5)
        self.assertEqual(self.po(), [])
        f.unlink()
        self.until(lambda: self.po())
        self.assertEqual(self.spawned[0].wait(30), 0)
        self.assertEqual(len(self.po()), 1)

    def test_hold_timer_stays_when_the_watcher_is_back_at_the_send(self):
        d = self.worker()
        sends, again = [], [True]  # the first send finds the wait held again

        def held(*_a):
            return again.pop() if sends and again else False

        with mock.patch.object(N, "held", held), \
                mock.patch.object(N, "cmd_alert", lambda *a, **kw: sends.append(a)):
            self.assertEqual(N.cmd_hold(d, 1), 0)
        self.assertEqual(len(sends), 2)

    def test_hold_timer_reads_a_changed_limit(self):
        def cached(repo):  # as the real one: read once, then from the cache
            if str(repo) not in N._SETTINGS:
                N._SETTINGS[str(repo)] = {"notify": copy.deepcopy(self.notify), "files": [], "warnings": [],
                                          "error": None, "project": str(repo)}
            return N._SETTINGS[str(repo)]

        looks = []

        def sleep(_s):
            looks.append(1)
            self.notify["session_hold_minutes"] = 0
            if len(looks) > 3:
                raise AssertionError("the timer kept the limit it first read")

        self.notify["session_hold_minutes"] = 60
        self.watcher()
        d = self.worker(since=self.now(5))
        with mock.patch.object(N, "settings_for", cached), mock.patch.object(N, "time", mock.Mock(wraps=time, sleep=sleep)):
            self.assertEqual(N.cmd_hold(d, 1), 0)
        self.assertEqual((len(looks), len(self.po())), (1, 1))

    def timer_with_reads(self, d, fails, looks, at_look=lambda n: None):
        """`cmd_hold` in this process over the real `settings_for`: the config read number `fails` names fails. Stops
        after `looks` looks; what was sent after each one is returned."""
        reads, sent = [], []

        class Stop(Exception):
            pass

        def cfg(repo, *args):
            reads.append(1)
            if fails(len(reads)):
                raise RuntimeError("config does not parse")
            return json.dumps({"notify": self.notify})

        def sleep(_s):
            sent.append((len(self.po()), len(self.banners())))
            if len(sent) >= looks:
                raise Stop()
            at_look(len(sent))

        with mock.patch.object(N, "settings_for", REAL_SETTINGS_FOR), mock.patch.object(N.tempo_procs, "cfg", cfg), \
                mock.patch.object(N, "time", mock.Mock(wraps=time, sleep=sleep)):
            try:
                N.cmd_hold(d, 1)
            except Stop:
                pass
        return sent

    def test_hold_timer_keeps_the_last_good_settings_when_a_read_fails(self):
        self.notify["session_hold_minutes"] = 60
        f = self.watcher()
        d = self.worker(since=self.now(20))
        self.assertEqual(self.timer_with_reads(d, lambda n: n == 2, looks=4), [(0, 0)] * 4)  # one failed read
        N._SETTINGS.clear()
        N._GOOD.clear()
        sent = self.timer_with_reads(d, lambda n: n > 1, looks=4,  # fails for good; the watcher stops at look 3
                                     at_look=lambda n: n == 3 and f.unlink())
        self.assertEqual(sent, [(0, 0)] * 3)  # the 4th look sends, and the timer ends
        self.assertEqual((len(self.po()), len(self.banners())), (1, 1))  # both channels of the last good read
        self.assertEqual([r for r in self.via(d) if r[1] == "config"], [])

    def test_hold_timer_with_no_good_read_waits_four_looks(self):
        self.notify["session_hold_minutes"] = 60
        self.watcher()
        d = self.worker(since=self.now(20))  # past the default limit of 10
        self.assertEqual(self.timer_with_reads(d, lambda n: True, looks=6), [(0, 0)] * 3)
        self.assertEqual((len(self.po()), len(self.banners())), (0, 1))  # the defaults: the desktop only

    def test_session_pick_cancels_the_emergency_receipt(self):
        import tempo_fleet
        self.notify["pushover"]["emergency_after_minutes"] = 1
        d = self.worker(since=self.now(2))
        rec = {"key": "K-1", "repo": str(self.repo), "cwd": str(self.repo), "task": "T-QA", "task_dir": str(d),
               "status": "WAITING", "backend": "headless", "request": "r", "flow": "feature", "created": time.time()}
        state_seed.seed_record("fleet", "K-1", rec, cache=self.cache)
        self.tick(self.now())
        self.assertEqual(len(self.po(priority="2")), 1)
        tempo_fleet.wake(rec, "a, the short way")
        self.assertEqual(self.cancels(), [])
        tempo_fleet.wake(rec, N.SESSION_PICK + "a")
        self.assertEqual(len(self.cancels()), 1)
        n = len(self.po())
        self.tick(self.now(-20))
        self.assertEqual(len(self.po()), n)

    def test_relay_overrides_a_session_pick(self):
        d = self.worker()
        N.answered(d, 1)
        self.assertTrue(self.held(d))
        self.assertEqual(self.po(), [])
        self.assertEqual(N.main(["relay", str(d)]), 0)
        self.assertEqual((len(self.po()), len(self.banners())), (1, 1))
        self.assertFalse(self.held(d))

    def test_limit_zero_holds_nothing(self):
        self.notify["session_hold_minutes"] = 0
        self.watcher()
        d = self.worker()
        self.alert(d)
        self.assertEqual((len(self.po()), self.spawned), (1, []))

    def test_late_alert_covers_due_steps(self):
        self.watcher()
        d = self.worker(since=self.now(61))
        self.alert(d)
        self.assertEqual(len(self.po()), 1)
        self.assertIn("60", self.steps(d))
        self.tick(self.now())
        self.assertEqual(len(self.po()), 1)

    def test_relay_and_timer_race_sends_once(self):
        f = self.watcher()
        d = self.worker()
        N.cmd_alert(d, say=lambda *_: None)
        f.unlink()  # the timer sends now, the relay too
        N.main(["relay", str(d)])
        self.assertEqual(self.spawned[0].wait(30), 0)
        N.main(["relay", str(d)])
        self.assertEqual(len(self.po()), 1)

    def test_one_hold_timer_per_wait(self):
        self.watcher()
        d = self.worker()
        N.cmd_alert(d, say=lambda *_: None)
        self.until(lambda: tempo_state.leased(self.lease_of(d, 1)))
        N.cmd_alert(d, say=lambda *_: None)
        self.assertTrue(N.ensure_hold(d))
        self.assertEqual(len(self.spawned), 1)
        self.st(d, "wait", "--clear")
        self.assertEqual(self.spawned[0].wait(30), 0)
        self.assertEqual(self.po(), [])

    def test_spawn_failure_alerts_at_once(self):
        self.watcher()
        d = self.worker()
        with mock.patch.object(N.tempo_os, "spawn", side_effect=OSError("no more processes")):
            self.alert(d)
        self.assertEqual(len(self.po()), 1)
        self.assertIn("1 waiting", self.po()[0]["form"]["message"])


class Dismiss(Base):
    def test_dismiss_stops_this_seq_only(self):
        d = self.task()
        self.at(NOW0)
        self.alert(d)
        out = []
        N.cmd_dismiss("T-QA", say=out.append)
        self.assertEqual(out, ["dismissed T-QA seq 1"])
        self.tick(at(16))
        self.assertEqual(len(self.po()), 1)
        rows = []
        N.cmd_list(False, say=rows.append)
        self.assertTrue(rows[0].endswith("dismissed"))
        self.st(d, "wait", "--clear")
        (d / "esc-2.md").write_text(ESC.format(q="Second?"))
        self.st(d, "wait", "esc-2.md", now=at(20))
        self.at(at(20))
        self.alert(d)
        self.assertEqual(len(self.po()), 2)
        rows = []
        N.cmd_list(False, say=rows.append)
        self.assertFalse(rows[0].endswith("dismissed"))
        self.assertEqual(N.cmd_dismiss(str(d / "nowhere"), say=lambda *_: None), 1)

    def two_repos(self, both_wait=True):
        repo2 = self.tmp / "repo2"
        repo2.mkdir()
        subprocess.run(["git", "init", "-q", str(repo2)], check=True)
        a = self.task("T-001", wait=both_wait)  # the same id in two repos; one of them waits, or both do
        b = self.task("T-001", repo=repo2)
        return a, b

    def test_a_shared_id_picks_the_waiting_folder(self):
        a, b = self.two_repos(both_wait=False)  # a is RUNNING; b waits
        self.assertEqual(self.state(b)["status"], "WAITING-ON-JORGE")
        self.assertEqual(self.state(a)["status"], "RUNNING")
        out = []
        self.assertEqual(N.cmd_dismiss("T-001", say=out.append), 0)
        self.assertEqual(out, ["dismissed T-001 seq 1"])
        self.assertTrue(self.ledger(b)["dismissed"])
        self.assertIsNone(self.ledger(a))
        o = []
        self.assertEqual(N.cmd_preview("T-001", say=o.append), 0)

    def test_two_waiting_tasks_with_one_id_are_refused(self):
        a, b = self.two_repos()
        for fn in (N.cmd_dismiss, N.cmd_preview):
            out = []
            self.assertEqual(fn("T-001", say=out.append), 1)
            self.assertEqual(out[0], "T-001 names several waiting tasks; give the folder:")
            self.assertEqual(sorted(out[1:]), sorted([str(a), str(b)]))
        self.assertEqual((self.ledger(a), self.ledger(b)), (None, None))
        rows = []
        N._AT = at(10)
        N.cmd_list(False, say=rows.append)
        self.assertEqual(sorted(r.split("  ")[0] for r in rows), sorted([str(a), str(b)]))
        self.assertEqual(N.cmd_dismiss(str(b), say=lambda *_: None), 0)  # the folder always works
        self.assertTrue(self.ledger(b)["dismissed"])
        self.mode("ok")

    def test_the_digest_line_of_a_shared_id_gives_the_folder(self):
        a, b = self.two_repos()
        ws = [w for w in N.open_waits(N.scan(N.clock()))]
        self.assertEqual(sorted(w["label"] for w in ws), sorted([str(a), str(b)]))

    def test_stale_waits_get_no_reminders(self):
        d = self.task(since="2026-12-10 09:00")
        self.tick("2026-12-14 09:00")  # four days
        self.assertEqual(self.reqs(), [])
        rows = []
        self.at("2026-12-14 09:00")
        N.cmd_list(False, say=rows.append)
        self.assertTrue(rows[0].endswith("stale"), rows)
        self.assertTrue(d.exists())


class Runner(Base):
    def test_every_run_rewrites_the_runner_record(self):
        rec = self.cache / "notify" / "runner.json"
        r = self.cli("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(rec.read_text()), {"script": str(NOTIFY), "python": sys.executable})
        rec.write_text(json.dumps({"script": "/old/v1/tempo_notify.py", "python": "/old/python"}))
        self.cli("list")
        self.assertEqual(json.loads(rec.read_text())["script"], str(NOTIFY))


class Event(Base):
    def rec(self, **kw):
        return {"key": "QA-2", "cwd": str(self.repo), "fleet": {"notify": True}, **kw}

    def test_remote_only_for_remote_statuses(self):
        N.event(self.rec(), "STALLED", "no output for 30 min")
        self.assertEqual(len(self.po()), 1)
        self.assertEqual(self.po()[0]["form"]["title"], "TEMPO fleet QA-2")
        self.assertEqual(len(self.banners()), 1)
        N.event(self.rec(), "DONE", "finished")
        self.assertEqual(len(self.po()), 1)  # a finished worker is news: the desktop only
        self.assertEqual(len(self.banners()), 2)
        self.notify["quiet_hours"] = {"start": "22:00", "end": "07:00"}
        self.at("2026-12-18 23:30")
        N.event(self.rec(), "DONE", "finished")
        self.assertEqual(self.held_rows(), [])  # not a remote status: nothing held

    def test_a_remote_event_in_quiet_hours_goes_into_the_digest(self):
        self.notify["quiet_hours"] = {"start": "22:00", "end": "07:00"}
        self.at("2026-12-18 23:30")
        N.event(self.rec(), "STALLED", "no output for 30 min")
        self.assertEqual(self.reqs(), [])  # nothing remote
        (call,) = self.banners()
        self.assertTrue(sys.platform != "darwin" or "sound name" not in call["argv"][-1])  # the banner is silent
        (e,) = self.held_rows()
        self.assertEqual((e["at"], e["key"], e["status"], e["text"], e["listed"]),
                         ("2026-12-18 23:30", "QA-2", "STALLED", "no output for 30 min", []))
        self.assertEqual(e["repo"], str(self.repo))
        N._AT = "2026-12-26 08:00"  # a week later the event is gone
        self.assertEqual(N.held_events(N.clock()), [])

    def test_fleet_switches_silence_it(self):
        N.event(self.rec(fleet={"notify": False}), "STALLED", "x")
        with mock.patch.dict(os.environ, {"TEMPO_FLEET_NOTIFY": "0"}):
            N.event(self.rec(), "STALLED", "x")
            N.alert(self.task(), 1, source="fleet")
        self.assertEqual((self.reqs(), self.banners()), ([], []))

    def test_alert_and_event_never_raise(self):
        N.alert(self.tmp / "no-such-task", 1)
        N.event({"key": "x"}, "STALLED", "x")
        N.event({}, "STALLED", "x")


TICKER = """
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import tempo_notify as N
by = json.loads(os.environ["QA_BY"])
N.settings_for = lambda r: {"notify": by[str(Path(r).resolve())], "files": [], "warnings": [], "error": None,
                            "project": str(Path(r).resolve())}
while not os.path.exists(sys.argv[2]):
    time.sleep(0.005)
N._AT = sys.argv[3]
N.cmd_tick(say=lambda *_: None)
"""


class Scope(Base):
    """Two projects, two Slack destinations: every Slack send goes to the task's own destination only."""
    DAY = "2026-12-19"

    def setUp(self):
        super().setUp()
        self.repos, self.by = {}, {}
        for name, dest in (("a", "acme"), ("b", "beta"), ("c", None), ("d", "acme")):
            r = self.tmp / name
            shutil.copytree(self._git_tpl, r)
            n = copy.deepcopy(BASE)
            n["quiet_hours"] = {"start": "22:00", "end": "07:00"}
            if dest:
                n["slack"]["webhook_url"] = f"{self.base}/hooks/{dest[0].upper()}"
                n["slack"]["destination"] = dest
            self.repos[name], self.by[str(r.resolve())] = r, n
        self.fake = lambda r: {"notify": self.by[str(Path(r).resolve())], "files": [], "warnings": [], "error": None,
                               "project": str(Path(r).resolve())}
        p = mock.patch.object(N, "settings_for", self.fake)
        p.start()
        self.addCleanup(p.stop)

    def tasks(self, names="abcd", since=NOW0):
        self.d = {n: self.task(f"T-{n.upper()}", since=since, repo=self.repos[n]) for n in names}

    def slack(self, path=None):
        return [r for r in self.reqs() if r["path"].startswith("/hooks") and (path is None or r["path"] == path)]

    def text(self, r):
        return json.dumps(r.get("json") or r.get("form") or r)

    def digest_day(self, day=None):
        return super().digest_day(day or self.DAY)

    def test_slack_key(self):
        a = self.fake(self.repos["a"])
        self.assertEqual(N.slack_key(a), "slack:acme")
        self.assertIsNone(N.slack_key(self.fake(self.repos["c"])))
        inline = {"notify": {**copy.deepcopy(BASE), "slack": {**BASE["slack"], "webhook_url": "http://x/hooks/S"}},
                  "project": "/p"}
        self.assertEqual(N.slack_key(inline), "slack:@/p")
        self.assertNotIn("hooks", N.slack_key(inline))
        off = copy.deepcopy(a)
        off["notify"]["enabled"] = False
        self.assertIsNone(N.slack_key(off))

    def test_each_repos_alert_goes_to_its_own_slack_destination(self):
        self.tasks("abc")
        self.at(NOW0)
        for n in "abc":
            self.alert(self.d[n])
        (ra,), (rb,) = self.slack("/hooks/A"), self.slack("/hooks/B")
        self.assertIn("T-A", self.text(ra))
        self.assertIn("T-B", self.text(rb))
        self.assertEqual(len(self.slack()), 2)
        self.assertFalse([r for r in self.slack() if "T-C" in self.text(r)])
        self.assertEqual(len(self.po()), 3)
        self.assertEqual(len(self.banners()), 3)

    def test_the_slack_queue_line_counts_its_own_destination_only(self):
        self.tasks()
        self.at(NOW0)
        self.alert(self.d["a"])
        (ra,) = self.slack("/hooks/A")
        self.assertIn("2 waiting, oldest", self.text(ra))
        for t in ("T-B", "T-C"):
            self.assertNotIn(t, self.text(ra))
        (pm,) = self.po()
        self.assertIn("4 waiting, oldest", pm["form"]["message"])

    def test_reminders_and_catch_up_go_to_their_own_destination(self):
        self.tasks()
        # the day's digests went out already: a tick after quiet_hours.end holds every step for the digest until then
        for k in ("pushover", "slack:acme", "slack:beta"):
            state_seed.seed_record("digest", f"2026-12-18/{k}", {"state": "sent", "attempts": 1})
        self.tick(at(5))
        self.assertEqual(len(self.slack("/hooks/A")), 2)
        self.assertEqual(len(self.slack("/hooks/B")), 1)
        self.assertEqual(sorted(t for t in ("T-A", "T-D") for r in self.slack("/hooks/A") if f"TEMPO {t}:" in self.text(r)),
                         ["T-A", "T-D"])
        self.assertIn("T-B", self.text(self.slack("/hooks/B")[0]))
        self.assertFalse([r for r in self.slack() if "T-C" in self.text(r)])
        self.assertEqual(len(self.po()), 4)
        self.tick(at(16))
        self.assertEqual((len(self.slack("/hooks/A")), len(self.slack("/hooks/B"))), (4, 2))
        rem = self.slack("/hooks/A")[2:] + self.slack("/hooks/B")[1:]
        self.assertTrue(all("(waiting 16 min)" in self.text(r) for r in rem), [self.text(r) for r in rem])
        self.assertFalse([r for r in self.slack() if "T-C" in self.text(r)])
        self.assertEqual(len(self.po()), 8)

    def test_a_fleet_event_goes_to_its_repos_destination(self):
        self.at(NOW0)
        N.event({"key": "QA-B", "cwd": str(self.repos["b"])}, "FAILED", "worker QA-B failed")
        N.event({"key": "QA-C", "cwd": str(self.repos["c"])}, "FAILED", "worker QA-C failed")
        (rb,) = self.slack()
        self.assertEqual(rb["path"], "/hooks/B")
        self.assertIn("TEMPO fleet QA-B", self.text(rb))
        self.assertEqual(len(self.po()), 2)

    def held_night(self):
        self.tasks(since="2026-12-18 23:10")
        self.at("2026-12-18 23:10")
        for n in "abcd":
            self.alert(self.d[n])
        self.at("2026-12-18 23:30")
        N.event({"key": "QA-B", "cwd": str(self.repos["b"])}, "FAILED", "worker QA-B failed")
        self.assertEqual(self.reqs(), [])

    def test_one_digest_per_destination_lists_only_its_repos(self):
        self.held_night()
        self.tick(f"{self.DAY} 07:05")
        (ra,), (rb,) = self.slack("/hooks/A"), self.slack("/hooks/B")
        self.assertEqual(len(self.slack()), 2)
        ta, tb = self.text(ra), self.text(rb)
        self.assertIn("TEMPO digest", ta)
        for t in ("T-A", "T-D"):
            self.assertIn(t, ta)
        for t in ("T-B", "T-C", "QA-B"):
            self.assertNotIn(t, ta)
        for t in ("T-B", "QA-B"):
            self.assertIn(t, tb)
        for t in ("T-A", "T-C", "T-D"):
            self.assertNotIn(t, tb)
        self.assertIn("2 waiting", ta)
        (pm,) = self.po()
        for t in ("T-A", "T-B", "T-C", "T-D", "QA-B"):
            self.assertIn(t, pm["form"]["message"])
        day = self.digest_day()
        self.assertEqual({k: v["state"] for k, v in day.items()}, {"pushover": "sent", "slack:acme": "sent", "slack:beta": "sent"})
        self.assertFalse([k for k in day if "hooks" in k])
        held = self.held_rows()
        self.assertEqual(sorted(held[0]["listed"]), ["pushover", "slack:beta"])
        self.tick(f"{self.DAY} 07:10")
        self.assertEqual((len(self.slack()), len(self.po())), (2, 1))  # the held steps stay covered by the digest

    def test_a_failing_destination_fails_alone_and_retries_alone(self):
        self.held_night()
        self.mode("http-500", only="/hooks/A")
        self.tick(f"{self.DAY} 07:05")
        day = self.digest_day()
        self.assertEqual((day["slack:acme"]["state"], day["slack:acme"]["attempts"], day["slack:beta"]["state"]),
                         ("failed", 1, "sent"))
        self.assertEqual(day["pushover"]["state"], "sent")
        self.mode("ok")
        n_b = len(self.slack("/hooks/B"))
        self.tick(f"{self.DAY} 07:10")
        self.assertEqual(len(self.slack("/hooks/A")), 2)
        self.assertEqual(len(self.slack("/hooks/B")), n_b)
        self.assertEqual(self.digest_day()["slack:acme"]["state"], "sent")
        self.assertEqual(self.digest_day()["slack:acme"]["attempts"], 2)
        held = self.held_rows()
        self.assertEqual(sorted(held[0]["listed"]), ["pushover", "slack:beta"])

    def test_a_failing_alert_fails_only_its_own_destination(self):
        self.tasks("ab")
        self.mode("http-500", only="/hooks/A")
        self.at(NOW0)
        self.alert(self.d["a"])
        self.alert(self.d["b"])
        self.assertTrue(self.via(self.d["a"], "slack", "alert")[0][2].startswith("failed:"))
        self.assertEqual(self.via(self.d["b"], "slack", "alert"), [("alert", "slack", "ok")])

    def test_two_concurrent_ticks_send_one_digest_per_destination(self):
        self.held_night()
        script = self.tmp / "ticker.py"
        script.write_text(TICKER)
        env = {**self.env, "QA_BY": json.dumps(self.by)}
        for day, order in (("2026-12-19", (0, 1)), ("2026-12-20", (1, 0))):
            gate = self.tmp / f"go-{day}"
            ps = [subprocess.Popen([sys.executable, str(script), str(SCRIPTS), str(gate), f"{day} 07:05"], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in (0, 1)]
            gate.write_text("go")
            for i in order:
                out, err = ps[i].communicate(timeout=60)
                self.assertEqual(ps[i].returncode, 0, err)
            self.assertEqual({k: v["state"] for k, v in self.digest_day(day).items()},
                             {"pushover": "sent", "slack:acme": "sent", "slack:beta": "sent"})
            digests = [r for r in self.slack() if "TEMPO digest" in self.text(r)]
            self.assertEqual((len([r for r in digests if r["path"] == "/hooks/A"]),
                              len([r for r in digests if r["path"] == "/hooks/B"])),
                             (1, 1) if day == "2026-12-19" else (2, 2), day)
            self.assertEqual(len([r for r in self.po() if r["form"]["title"] == "TEMPO digest"]),
                             1 if day == "2026-12-19" else 2)

    def test_the_test_command_names_the_destination(self):
        out = []
        self.assertEqual(N.cmd_test(self.repos["a"], say=out.append), 0)
        self.assertIn("slack (webhook, destination acme): OK", out)
        self.assertEqual(len(self.slack("/hooks/A")), 1)
        out = []
        N.cmd_test(self.repos["c"], say=out.append)
        self.assertFalse([l for l in out if l.startswith("slack")], out)
        self.assertEqual(len(self.slack()), 1)

    def test_list_shows_each_waits_destination(self):
        self.tasks()
        out = []
        N.cmd_list(True, say=out.append)
        rows = {r["task"]: r["slack"] for r in json.loads("\n".join(out))["waits"]}
        self.assertEqual(rows, {"T-A": "acme", "T-B": "beta", "T-C": None, "T-D": "acme"})
        out = []
        N.cmd_list(False, say=out.append)
        ends = {l.split()[0]: l.split()[-1] for l in out}
        self.assertEqual(ends["T-A"], "slack:acme")
        self.assertEqual(ends["T-B"], "slack:beta")
        self.assertFalse([w for w in out if w.startswith("T-C") and "slack:" in w])
        inline = self.by[str(self.repos["c"].resolve())]
        inline["slack"]["webhook_url"] = f"{self.base}/hooks/Z"
        out = []
        N.cmd_list(True, say=out.append)
        self.assertEqual({r["task"]: r["slack"] for r in json.loads("\n".join(out))["waits"]}["T-C"], "inline")


class NoImport(unittest.TestCase):
    def test_the_record_of_a_send_starts_no_import(self):
        with mock.patch.object(N.subprocess, "run") as run:
            N.record({"dir": "/nowhere/.tempo/T-001", "seq": 1, "st": {}}, "alert", "slack", "ok", None)
        self.assertEqual(run.call_args.args[0][2:4], ["--no-import", "notified"])


if __name__ == "__main__":
    unittest.main()
