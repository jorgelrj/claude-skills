"""Tests for tempo_notify.py: the wait ledger, text, queue, kinds, ladder, quiet hours, digest, receipts and the commands.

Run: python3 -m unittest discover -s <plugin>/tests -p test_notify.py
Nothing here reaches Pushover or Slack or shows a banner: every test points TEMPO_PUSHOVER_API and TEMPO_SLACK_API at
the local stand-in (tests/notify_standin.py), puts its recording `osascript` and `notify-send` stubs first on PATH, and
points TEMPO_CACHE and TEMPO_NOTIFY_FILE at its own temp folder. Most tests call the notifier in this process with its
settings faked; the Alert, TestCommand, Secrets and Runner tests run the CLI with the real config.
"""
import copy
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))
import notify_standin  # noqa: E402
import tempo_notify as N  # noqa: E402
import tempo_procs  # noqa: E402

STATE = SCRIPTS / "tempo_state.py"
NOTIFY = SCRIPTS / "tempo_notify.py"
STANDIN = HERE / "notify_standin.py"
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
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-notify-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = self.tmp / "cache"
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.bin, self.stubs, self.log = self.tmp / "bin", self.tmp / "stubs.jsonl", self.tmp / "req.jsonl"
        notify_standin.write_stubs(str(self.bin), str(self.stubs))
        self.proc = subprocess.Popen([sys.executable, str(STANDIN), "--port", "0", "--log", str(self.log)],
                                     stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._stop)
        line = self.proc.stdout.readline().strip()
        self.assertTrue(line.startswith("STANDIN READY "), line)
        self.base = f"http://127.0.0.1:{line.split()[-1]}"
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
                  mock.patch.dict(N._SETTINGS, clear=True), mock.patch.dict(N._REPOS, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.notify = copy.deepcopy(BASE)
        fake = mock.patch.object(N, "settings_for", lambda repo: {"notify": self.notify, "files": [], "warnings": [],
                                                                   "error": None})
        fake.start()
        self.addCleanup(fake.stop)

    def _stop(self):
        self.proc.terminate()
        self.proc.wait(5)
        self.proc.stdout.close()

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
        r = subprocess.run([sys.executable, str(STATE), args[0], str(d), *map(str, args[1:])], capture_output=True, text=True,
                           env=e)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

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
        return json.loads((Path(d) / "state.json").read_text())

    def ledger(self, d):
        return json.loads(N.Ledger(d).path.read_text())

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
        return subprocess.run([sys.executable, str(NOTIFY), *map(str, args)], capture_output=True, text=True,
                              env={**self.env, **env}, cwd=self.repo)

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
        self.proc.terminate()
        self.proc.wait(5)  # nothing listens on the stand-in's port any more
        self.notify_file.write_text("pushover:\n  user_key: uQA\n  app_token: aQA\n")
        d = self.task(wait=False)
        env = {k: v for k, v in self.env.items() if k != "TEMPO_NOTIFY"}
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
        events = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()]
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
        for i in range(20):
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
        self.assertEqual(len(self.banners()), 20)
        for i in range(20):
            self.assertEqual(len(self.via(self.repo / ".tempo" / f"T-R{i}", "pushover")), 1)

    def test_a_stale_claim_is_taken_over(self):
        d = self.task()
        self.assertEqual(N.claim(d, 1, "T-QA", "alert", "pushover")[0], "go")  # a process claims and dies
        out = self.alert(d)
        self.assertIn("alert: pushover already claimed for seq 1", out)  # young: not free
        self.assertEqual(len(self.po()), 0)
        with N.Ledger(d) as L:
            L.data["steps"]["alert"]["pushover"]["at"] -= 300
            L.save()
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
        (d / "state.json").write_text(json.dumps(st))
        out = self.alert(d)
        self.assertEqual(len(self.po()), before + 1, out)
        led = self.ledger(d)
        self.assertEqual((led["seq"], led["owner"]), (1, {"task": "T-QA", "started": "2026-01-01 09:00"}))

    def test_an_old_ledger_without_owner_is_adopted_or_reset(self):
        d = self.task()
        self.alert(d)
        led = self.ledger(d)
        del led["owner"]  # written before owners existed
        N.Ledger(d).path.write_text(json.dumps(led))
        self.assertIn("alert: pushover already sent for seq 1", self.alert(d))  # kept
        self.assertEqual(self.ledger(d)["owner"]["task"], "T-QA")
        led = self.ledger(d)
        del led["owner"]
        led["seq"] = 3  # higher than the state's wait_seq 1: it belongs to another task
        N.Ledger(d).path.write_text(json.dumps(led))
        before = len(self.po())
        self.alert(d)
        self.assertEqual(len(self.po()), before + 1)
        self.assertEqual(self.ledger(d)["seq"], 1)

    def test_a_stale_claim_is_taken_over_by_a_tick(self):
        d = self.task()
        N.claim(d, 1, "T-QA", "alert", "pushover")
        with N.Ledger(d) as L:
            L.data["steps"]["alert"]["pushover"]["at"] -= 300
            L.save()
        self.tick(at(1))
        self.assertEqual(len(self.po()), 1)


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
        with N.Ledger(self.d) as L:
            L.data["receipt"]["expire"] = 1.0
            L.save()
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
        self.yaml("pushover:\n  user_key: uQA\n  app_token: aQA\nslack:\n  bot_token: xoxb-QA\n  channel: U0QA\n")
        r = self.cli("test", "--repo", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = r.stdout.splitlines()
        for want in ("pushover: OK", "slack (bot, DM to U0QA): OK", "desktop: OK"):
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
        self.assertIn("slack (bot, DM to U0QA): FAILED: not_in_channel — invite the bot: /invite @<app>", r.stdout)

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

    def test_prints_the_settings_warnings(self):
        self.yaml("slack:\n  webhook_url: " + self.webhook() + "\n  bot_token: xoxb-QA\n  channel: C0QA\n")
        self.notify_file.chmod(0o644)
        r = self.cli("test", "--repo", self.repo)
        out = r.stdout.splitlines()
        self.assertTrue(any(l.startswith("WARN: ") and "chmod 600" in l for l in out), out)
        self.assertIn("slack: both webhook_url and bot_token are set; the bot is used", out)
        self.assertTrue(any(l.startswith("read ") and "notify.yaml" in l for l in out), out)
        self.assertIn("slack (bot, channel C0QA): OK", out)


class Secrets(Base):
    SECRETS = ("aQA", "uQA", "xoxb-QA", "B0/QA")

    def test_no_secret_in_any_written_file_or_output(self):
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
        self.proc.terminate()
        self.proc.wait(5)
        d2 = self.task("T-QB", wait=False)
        r = subprocess.run([sys.executable, str(STATE), "wait", str(d2), "esc-1.md"], capture_output=True, text=True,
                           env={**env, "TEMPO_NOTIFY_SYNC": "1"})
        seen += [r.stdout, r.stderr]
        r = self.cli("test")
        seen += [r.stdout, r.stderr]
        files = [p for p in list(self.repo.rglob("*")) + list(self.cache.rglob("*")) if p.is_file() and ".git/" not in str(p)]
        self.assertTrue(any(p.name == "state.json" for p in files) and any("notify" in str(p) for p in files))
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
        (self.repo / ".tempo" / "T-QA" / "state.json").write_text("{not json")
        r = self.cli("tick", "--at", at(300))
        self.assertEqual(r.returncode, 0)
        self.assertIn("unreadable", r.stdout)

    def test_a_gone_task_is_reported_once_and_dropped(self):
        a = self.task("T-QA")
        b = self.task("T-QB")
        c = self.task("T-QC")
        shutil.rmtree(b)
        (c / "state.json").write_text("{not json")
        records = lambda: sorted(p.name for p in (self.cache / "tasks").glob("*.json"))  # noqa: E731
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
        (d / "state.json").write_text(json.dumps(st))
        if events:
            keep = [l for l in (d / "events.jsonl").read_text().splitlines() if json.loads(l).get("ev") != "wait"]
            (d / "events.jsonl").write_text("\n".join(keep) + "\n")

    def wait_event_time(self, d):
        e = [json.loads(l) for l in (d / "events.jsonl").read_text().splitlines() if '"wait"' in l][-1]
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
        lines = [json.loads(l) for l in (d / "events.jsonl").read_text().splitlines()]
        for e in lines:
            if e.get("ev") == "wait":
                e["at"] = old
        (d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in lines) + "\n")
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
        day = json.loads((self.cache / "notify" / "digest.json").read_text())["2026-12-19"]
        self.assertEqual((day["pushover"]["state"], day["slack"]["state"], day["slack"]["attempts"]), ("sent", "failed", 1))
        for m in ("07:10", "07:15", "07:20"):
            self.tick(f"2026-12-19 {m}")
        day = json.loads((self.cache / "notify" / "digest.json").read_text())["2026-12-19"]
        self.assertEqual(day["slack"]["attempts"], 3)  # at most three, then no more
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
        self.assertEqual(json.loads((self.cache / "notify" / "held.json").read_text())[0]["listed"], ["pushover", "slack"])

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
        self.assertFalse(N.Ledger(a).path.exists())
        o = []
        self.assertEqual(N.cmd_preview("T-001", say=o.append), 0)

    def test_two_waiting_tasks_with_one_id_are_refused(self):
        a, b = self.two_repos()
        for fn in (N.cmd_dismiss, N.cmd_preview):
            out = []
            self.assertEqual(fn("T-001", say=out.append), 1)
            self.assertEqual(out[0], "T-001 names several waiting tasks; give the folder:")
            self.assertEqual(sorted(out[1:]), sorted([str(a), str(b)]))
        self.assertFalse(N.Ledger(a).path.exists() or N.Ledger(b).path.exists())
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
        self.assertFalse((self.cache / "notify" / "held.json").exists())  # not a remote status: nothing held

    def test_a_remote_event_in_quiet_hours_goes_into_the_digest(self):
        self.notify["quiet_hours"] = {"start": "22:00", "end": "07:00"}
        self.at("2026-12-18 23:30")
        N.event(self.rec(), "STALLED", "no output for 30 min")
        self.assertEqual(self.reqs(), [])  # nothing remote
        (call,) = self.banners()
        self.assertTrue(sys.platform != "darwin" or "sound name" not in call["argv"][-1])  # the banner is silent
        (e,) = json.loads((self.cache / "notify" / "held.json").read_text())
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


if __name__ == "__main__":
    unittest.main()
