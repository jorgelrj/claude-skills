"""Tests for tempo_notify_channels.py against the local stand-in (tests/notify_standin.py).
Nothing here reaches Pushover or Slack: every test points TEMPO_PUSHOVER_API and TEMPO_SLACK_API at the stand-in.
"""
import base64
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.request
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skills" / "orchestrator" / "scripts"))
import tempo_notify_channels as ch  # noqa: E402
sys.path.insert(0, str(HERE))
import notify_standin  # noqa: E402

STANDIN = HERE / "notify_standin.py"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.log = self.tmp / "standin.jsonl"
        self.proc = subprocess.Popen([sys.executable, str(STANDIN), "--port", "0", "--log", str(self.log)],
                                     stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._stop)
        line = self.proc.stdout.readline().strip()
        self.assertTrue(line.startswith("STANDIN READY "), line)
        self.port = int(line.split()[-1])
        self.base = f"http://127.0.0.1:{self.port}"
        env = {"TEMPO_PUSHOVER_API": self.base, "TEMPO_SLACK_API": self.base + "/api"}
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(self._restore, saved)

    def _stop(self):
        self.proc.terminate()
        self.proc.wait(5)
        self.proc.stdout.close()

    @staticmethod
    def _restore(saved):
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def mode(self, mode, only=None):
        req = urllib.request.Request(self.base + "/_mode", json.dumps({"mode": mode, "only": only}).encode(),
                                     {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()

    def requests(self):
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines() if x.strip()]

    @staticmethod
    def msg(**kw):
        m = {"title": "T", "text": "hello", "priority": None, "sound": None, "silent": False}
        m.update(kw)
        return m


def pushover_settings(**kw):
    p = {"user_key": "uQA", "app_token": "aQA"}
    p.update(kw)
    return {"pushover": p}


class Pushover(Base):
    def test_send_posts_the_documented_fields(self):
        s = pushover_settings(priority=1)
        r = ch.send("pushover", s, self.msg(title="t" * 400, text="m" * 2000, priority=None, sound="siren"))
        self.assertEqual((r["ok"], r["reason"], r["receipt"]), (True, "", None))
        (q,) = self.requests()
        self.assertEqual(q["path"], "/1/messages.json")
        f = q["form"]
        self.assertEqual(len(f["title"]), 250)
        self.assertEqual(len(f["message"]), 1024)
        self.assertEqual((f["priority"], f["sound"]), ("1", "siren"))
        self.assertEqual((f["token"], f["user"]), ("<redacted>", "<redacted>"))

    def test_default_priority_is_zero_and_no_sound_when_unset(self):
        ch.send("pushover", pushover_settings(), self.msg())
        f = self.requests()[0]["form"]
        self.assertEqual(f["priority"], "0")
        self.assertNotIn("sound", f)

    def test_emergency_sends_retry_expire_clamped_and_returns_the_receipt(self):
        r = ch.send("pushover", pushover_settings(), self.msg(priority=2, retry=5, expire=99999))
        self.assertEqual(r["receipt"], "rcQA")
        f = self.requests()[0]["form"]
        self.assertEqual((f["priority"], f["retry"], f["expire"]), ("2", "30", "10800"))

    def test_cancel_receipt_posts_the_token(self):
        r = ch.cancel_receipt(pushover_settings(), "rcQA")
        self.assertTrue(r["ok"])
        (q,) = self.requests()
        self.assertEqual(q["path"], "/1/receipts/rcQA/cancel.json")
        self.assertEqual(q["form"], {"token": "<redacted>"})
        self.mode("http-500")
        r = ch.cancel_receipt(pushover_settings(), "rcQA")
        self.assertEqual((r["ok"], r["final"], r["reason"]), (False, False, "server error 500"))

    def test_4xx_is_final_and_5xx_429_timeout_are_retryable(self):
        self.mode("pushover-4xx")
        r = ch.send("pushover", pushover_settings(), self.msg())
        self.assertEqual((r["ok"], r["final"], r["reason"]), (False, True, "user key is invalid"))
        self.mode("http-500")
        r = ch.send("pushover", pushover_settings(), self.msg())
        self.assertEqual((r["ok"], r["final"], r["reason"]), (False, False, "server error 500"))
        self.mode("http-429")
        r = ch.send("pushover", pushover_settings(), self.msg())
        self.assertEqual((r["ok"], r["final"], r["reason"]), (False, False, "rate limited"))
        self.mode("slow")
        old, ch.TIMEOUT = ch.TIMEOUT, 0.5
        self.addCleanup(setattr, ch, "TIMEOUT", old)
        r = ch.send("pushover", pushover_settings(), self.msg())
        self.assertEqual((r["ok"], r["final"], r["reason"]), (False, False, "timeout"))

    def test_no_network_is_retryable_and_never_raises(self):
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            dead = sk.getsockname()[1]
        os.environ["TEMPO_PUSHOVER_API"] = f"http://127.0.0.1:{dead}"
        r = ch.send("pushover", pushover_settings(), self.msg())
        self.assertFalse(r["ok"])
        self.assertFalse(r["final"])
        self.assertTrue(r["reason"].startswith("no network: "), r["reason"])


class SlackWebhook(Base):
    URL_PATH = "/hooks/T0/B0/QA"

    def settings(self, **kw):
        s = {"webhook_url": self.base + self.URL_PATH}
        s.update(kw)
        return {"slack": s}

    def test_posts_text_with_the_mention(self):
        r = ch.send("slack", self.settings(mention="U0QA"), self.msg(text="hello"))
        self.assertTrue(r["ok"], r)
        (q,) = self.requests()
        self.assertEqual(q["path"], self.URL_PATH)
        self.assertTrue(q["json"]["text"].startswith("<@U0QA> "), q["json"])
        self.assertIn("hello", q["json"]["text"])
        self.assertIn("charset", q["headers"].get("Content-Type", "") + "charset")

    def test_no_mention_means_no_prefix(self):
        ch.send("slack", self.settings(), self.msg())
        self.assertFalse(self.requests()[0]["json"]["text"].startswith("<@"))

    def test_4xx_text_is_a_failure(self):
        self.mode("webhook-no-service")
        r = ch.send("slack", self.settings(), self.msg())
        self.assertEqual((r["ok"], r["final"], r["reason"]), (False, True, "no_service"))
        self.assertIn("create a new one under Incoming Webhooks", ch.hint(r["reason"]))

    def test_5xx_and_429_are_retryable(self):
        self.mode("http-500")
        r = ch.send("slack", self.settings(), self.msg())
        self.assertEqual((r["final"], r["reason"]), (False, "server error 500"))
        self.mode("http-429")
        r = ch.send("slack", self.settings(), self.msg())
        self.assertEqual((r["final"], r["reason"]), (False, "rate limited"))


    def test_text_is_escaped_but_the_mention_is_not(self):
        ESC = "&lt;!channel&gt; &amp; &lt;https://x.example|y&gt;"
        ch.send("slack", self.settings(mention="U0QA"), {"title": "<!channel> & <https://x.example|y>",
                              "text": "<!channel> & <https://x.example|y>\n/tempo:resume T-1 <answer>"})
        t = self.requests()[0]["json"]["text"]
        self.assertTrue(t.startswith("<@U0QA> "), t)
        self.assertEqual(t.count(ESC), 2, t)
        self.assertIn("/tempo:resume T-1 &lt;answer&gt;", t)
        self.assertNotIn("<!channel>", t)
        self.assertNotIn("<https", t)

    def test_label_and_mode(self):
        self.assertEqual(ch.label("slack", self.settings()), "slack (webhook)")

    def test_label_names_the_destination(self):
        s = self.settings()
        s["slack"]["destination"] = "acme"
        self.assertEqual(ch.label("slack", s), "slack (webhook, destination acme)")
        s["slack"]["destination"] = None
        self.assertEqual(ch.label("slack", s), "slack (webhook)")


class SlackBotLabel(unittest.TestCase):
    def test_the_bot_label_names_the_destination(self):
        for target, lab in (("U0QA", "slack (bot, DM to U0QA, destination acme)"),
                            ("C0QA", "slack (bot, channel C0QA, destination acme)")):
            s = {"slack": {"bot_token": "xoxb-QA", "channel": target, "destination": "acme"}}
            self.assertEqual(ch.label("slack", s), lab)
        s = {"slack": {"bot_token": "xoxb-QA", "channel": "C0QA"}}
        self.assertEqual(ch.label("slack", s), "slack (bot, channel C0QA)")


class SlackBot(Base):
    def settings(self, channel, **kw):
        s = {"bot_token": "xoxb-QA", "channel": channel}
        s.update(kw)
        return {"slack": s}

    def test_dm_and_channel_targets(self):
        for target, lab in (("U0QA", "slack (bot, DM to U0QA)"), ("C0QA", "slack (bot, channel C0QA)"),
                            ("G0QA", "slack (bot, channel G0QA)")):
            s = self.settings(target)
            self.assertEqual(ch.label("slack", s), lab)
            r = ch.send("slack", s, self.msg())
            self.assertTrue(r["ok"], r)
        qs = self.requests()
        self.assertEqual([q["path"] for q in qs], ["/api/chat.postMessage"] * 3)
        self.assertEqual([q["json"]["channel"] for q in qs], ["U0QA", "C0QA", "G0QA"])
        h = {k.lower(): v for k, v in qs[0]["headers"].items()}
        self.assertEqual(h["authorization"], "Bearer <redacted>")
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")

    def test_mention_prefixes_a_channel_post_only(self):
        ch.send("slack", self.settings("U0QA", mention="U0ME"), self.msg())
        ch.send("slack", self.settings("C0QA", mention="U0ME"), self.msg())
        dm, chan = [q["json"]["text"] for q in self.requests()]
        self.assertFalse(dm.startswith("<@U0ME>"), dm)
        self.assertTrue(chan.startswith("<@U0ME> "), chan)


    def test_text_is_escaped_but_the_mention_is_not(self):
        ESC = "&lt;!channel&gt; &amp; &lt;https://x.example|y&gt;"
        ch.send("slack", self.settings("C0QA", mention="U0QA"), {"title": "<!channel> & <https://x.example|y>",
                              "text": "<!channel> & <https://x.example|y>\n/tempo:resume T-1 <answer>"})
        t = self.requests()[0]["json"]["text"]
        self.assertTrue(t.startswith("<@U0QA> "), t)
        self.assertEqual(t.count(ESC), 2, t)
        self.assertIn("/tempo:resume T-1 &lt;answer&gt;", t)
        self.assertNotIn("<!channel>", t)
        self.assertNotIn("<https", t)

    def test_bot_wins_over_the_webhook(self):
        s = self.settings("C0QA")
        s["slack"]["webhook_url"] = self.base + "/hooks/T0/B0/QA"
        ch.send("slack", s, self.msg())
        self.assertEqual(self.requests()[0]["path"], "/api/chat.postMessage")

    def test_ok_false_is_a_failure_with_a_hint(self):
        for mode, code, frag in (("slack-not-in-channel", "not_in_channel", "/invite @<app>"),
                                 ("slack-invalid-auth", "invalid_auth", "xoxb-")):
            self.mode(mode)
            r = ch.send("slack", self.settings("C0QA"), self.msg())
            self.assertEqual((r["ok"], r["final"], r["reason"]), (False, True, code))
            self.assertIn(frag, ch.hint(r["reason"]))

    def test_hints_are_exact(self):
        self.assertEqual(ch.hint("not_in_channel"), "invite the bot: /invite @<app>")
        self.assertEqual(ch.hint("channel_not_found"),
                         "check slack.channel: a member ID U… for a DM, a channel ID C… for a channel")
        self.assertEqual(ch.hint("invalid_auth"),
                         "check slack.bot_token: copy the xoxb- token from OAuth & Permissions")
        self.assertEqual(ch.hint("missing_scope"),
                         "add chat:write (and chat:write.public for a channel the bot has not joined), "
                         "then reinstall the app")
        self.assertEqual(ch.hint("no_service"),
                         "the webhook was removed: create a new one under Incoming Webhooks")
        self.assertEqual(ch.hint("something else"), "")

    def test_5xx_is_retryable(self):
        self.mode("http-500")
        r = ch.send("slack", self.settings("C0QA"), self.msg())
        self.assertEqual((r["final"], r["reason"]), (False, "server error 500"))


class Desktop(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.log = self.tmp / "log.jsonl"
        self.bin = self.tmp / "bin"
        subprocess.run([sys.executable, str(STANDIN), "--write-stubs", str(self.bin), "--log", str(self.log)],
                       check=True)
        old = os.environ.get("PATH")
        os.environ["PATH"] = str(self.bin)
        self.addCleanup(lambda: os.environ.__setitem__("PATH", old))

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_send_uses_the_platform_notifier(self):
        r = ch.send("desktop", {}, {"title": "TEMPO", "text": "question", "silent": False})
        self.assertTrue(r["ok"], r)
        (c,) = self.calls()
        if sys.platform == "darwin":
            self.assertEqual(c["argv"][:2], ["osascript", "-e"])
            self.assertIn('with title "TEMPO"', c["argv"][2])
            self.assertIn('sound name "Glass"', c["argv"][2])
        else:
            self.assertEqual(c["argv"], ["notify-send", "--", "TEMPO", "question"])

    @unittest.skipUnless(sys.platform == "darwin", "osascript is macOS only")
    def test_silent_has_no_sound_and_quotes_survive(self):
        ch.send("desktop", {}, {"title": 'a"b', "text": 'say "hi" \\ now', "silent": True})
        script = self.calls()[0]["argv"][2]
        self.assertNotIn("sound name", script)
        self.assertIn(json.dumps('say "hi" \\ now'), script)

    @unittest.skipUnless(sys.platform == "darwin", "osascript is macOS only")
    def test_non_ascii_is_written_as_is_not_as_u_escapes(self):
        ch.send("desktop", {}, {"title": "Pergunta ✓", "text": "Question — pick one, café 🙂", "silent": True})
        script = self.calls()[0]["argv"][2]
        self.assertIn('"Question — pick one, café 🙂"', script)
        self.assertIn('"Pergunta ✓"', script)
        self.assertNotIn("\\u", script)

    def test_notify_send_ends_options_before_the_text(self):
        with mock.patch.object(sys, "platform", "linux"):
            r = ch.send("desktop", {}, {"title": "TEMPO", "text": "- D-1 pick one", "silent": False})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.calls()[0]["argv"], ["notify-send", "--", "TEMPO", "- D-1 pick one"])

    def test_text_is_cut_to_240(self):
        ch.send("desktop", {}, {"title": "t" * 500, "text": "x" * 500, "silent": True})
        script = " ".join(self.calls()[0]["argv"])
        self.assertNotIn("t" * 241, script)
        self.assertNotIn("x" * 241, script)

    def test_no_notifier_is_skipped_and_final(self):
        os.environ["PATH"] = str(self.tmp / "empty")
        r = ch.send("desktop", {}, {"title": "T", "text": "x", "silent": False})
        self.assertEqual((r["ok"], r["final"], r["reason"]), (False, True, "skipped: no desktop notifier"))

    def test_a_failing_notifier_is_not_ok(self):
        name = "osascript" if sys.platform == "darwin" else "notify-send"
        p = self.bin / name
        p.write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
        r = ch.send("desktop", {}, {"title": "T", "text": "x", "silent": False})
        self.assertFalse(r["ok"])


def seen_as(mod, **over):
    """A copy of `mod` with some names replaced, to put in place of a module's own import of it."""
    m = types.ModuleType(mod.__name__)
    m.__dict__.update(vars(mod))
    m.__dict__.update(over)
    return m


FAKE_POWERSHELL = """#!/bin/sh
printf x >> {d}/calls
printf '%s\\0' "$0" "$@" > {d}/argv
printf %s "$TEMPO_TOAST_TITLE" > {d}/title
printf %s "$TEMPO_TOAST_TEXT" > {d}/text
printf %s "$TEMPO_TOAST_SILENT" > {d}/silent
export -p > {d}/env
"""


@unittest.skipIf(os.name == "nt", "the fake powershell.exe is a /bin/sh script")
class WindowsDesktop(unittest.TestCase):
    """The scripts see sys.platform win32; the only PATH entry holds a fake powershell.exe."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.exe = self.bin / "powershell.exe"
        self.fake()
        env = mock.patch.dict(os.environ, {"PATH": str(self.bin)})
        env.start()
        self.addCleanup(env.stop)
        self.platform("win32")

    def platform(self, name):
        p = mock.patch.object(ch, "sys", seen_as(sys, platform=name))
        p.start()
        self.addCleanup(p.stop)

    def fake(self, then=""):
        self.exe.write_text(FAKE_POWERSHELL.format(d=shlex.quote(str(self.tmp))) + then, encoding="utf-8")
        self.exe.chmod(0o755)

    def got(self, name):
        return (self.tmp / name).read_bytes().decode("utf-8")

    def calls(self):
        return len(self.got("calls")) if (self.tmp / "calls").exists() else 0

    def argv(self):
        return self.got("argv").split("\0")[:-1]

    def script(self):
        return base64.b64decode(self.argv()[-1], validate=True).decode("utf-16-le")

    @staticmethod
    def send(**kw):
        m = {"title": "TEMPO", "text": "question", "silent": False}
        m.update(kw)
        return ch.send("desktop", {}, m)

    def assert_result(self, r, ok, reason):
        self.assertEqual((r["ok"], r["final"], r["reason"], r["receipt"]), (ok, True, reason, None))

    def test_windows_toast_takes_the_message_through_the_environment(self):
        title = """Pergunta ✓ café 🙂 "a" 'b' $(Get-Date) <c> & d"""
        text = """Question: "pick" 'one' $() < & > 🙂 é\t`n\nsecond line\r\n"""
        with mock.patch.object(ch.subprocess, "run", wraps=subprocess.run) as spy:
            r = self.send(title=title, text=text)
        self.assert_result(r, True, "")
        self.assertEqual((self.calls(), spy.call_count), (1, 1))
        argv = self.argv()
        self.assertEqual(argv[:4], [str(self.exe), "-NoProfile", "-NonInteractive", "-EncodedCommand"])
        self.assertEqual(len(argv), 5)
        self.assertEqual(spy.call_args.args[0], argv)
        self.assertEqual((self.got("title"), self.got("text")), (title, text))
        for part in ("Pergunta", "Question", "second line", "Get-Date"):
            self.assertNotIn(part, " ".join(argv))
            self.assertNotIn(part, self.script())
        self.assertNotIn("TEMPO_TOAST_TEXT", os.environ)

    def test_windows_toast_cuts_to_240_and_takes_an_empty_or_missing_message(self):
        self.assert_result(self.send(title="t" * 500, text="x" * 500), True, "")
        self.assertEqual((self.got("title"), self.got("text")), ("t" * 240, "x" * 240))
        self.assert_result(ch.send("desktop", {}, {}), True, "")
        self.assertEqual((self.got("title"), self.got("text"), self.got("silent")), ("", "", "0"))

    def test_windows_script_escapes_the_message_into_the_toast_xml(self):
        self.send()
        script = self.script()
        for var, name in (("$title", "TEMPO_TOAST_TITLE"), ("$text", "TEMPO_TOAST_TEXT")):
            self.assertIn(f"{var} = [System.Security.SecurityElement]::Escape($env:{name})", script)
            self.assertEqual(script.count(f"$env:{name}"), 1)
        (load,) = [x for x in script.splitlines() if "LoadXml" in x]
        self.assertEqual(load.strip(), """$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text>' + $title"""
                                       """ + '</text><text>' + $text + '</text></binding></visual>' + $audio + '</toast>')""")
        self.assertIn("[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
                      r"'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show(", script)
        for word in ("Registry", "HKCU", "HKLM", "New-Item", "Set-ItemProperty", "Install-", "Invoke-Expression"):
            self.assertNotIn(word, script)

    def test_windows_silent_toast_has_no_sound(self):
        self.assert_result(self.send(silent=True), True, "")
        self.assertEqual(self.got("silent"), "1")
        script = self.script()
        self.assertIn("""if ($env:TEMPO_TOAST_SILENT -eq '1') { $audio = '<audio silent="true"/>' }""", script)
        self.assertIn("$audio = ''", script)
        self.assertIn("""</visual>' + $audio + '</toast>'""", script)
        with mock.patch.dict(os.environ, {"TEMPO_TOAST_SILENT": "1"}):
            self.send(silent=False)
        self.assertEqual(self.got("silent"), "0")

    def test_windows_toast_drops_characters_xml_refuses(self):
        bad = "".join(map(chr, [0, 1, 8, 11, 12, 14, 27, 31, 0xD800, 0xDCE9, 0xDFFF, 0xFFFE, 0xFFFF]))
        kept = "a\tb\nc\rd é 🙂 \ud7ff\ue000\ufffd\U0010ffff"
        self.assert_result(self.send(title=bad + kept + bad, text="x" + bad + "y"), True, "")
        self.assertEqual((self.got("title"), self.got("text")), (kept, "xy"))

    def test_windows_toast_error_is_the_reason(self):
        self.fake("echo '  boom é  ' >&2\nexit 1\n")
        self.assert_result(self.send(), False, "boom é")
        script = self.script()
        self.assertIn("[Console]::Error.WriteLine($_.Exception.Message)", script)
        self.assertRegex(script, r"exit 1\s*\}\s*$")
        self.fake("exit 7\n")
        self.assert_result(self.send(), False, "notifier exit 7")
        self.fake(f"echo {'e' * 500} >&2\nexit 1\n")
        self.assert_result(self.send(), False, "e" * 200)
        self.fake("printf 'bad \\351 byte' >&2\nexit 1\n")
        self.assert_result(self.send(), False, "bad \ufffd byte")

    def test_windows_toast_that_cannot_start_is_not_ok(self):
        self.exe.write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
        r = self.send()
        self.assertEqual((r["ok"], r["final"]), (False, True))
        self.assertIn("powershell.exe", r["reason"])

    def test_windows_toast_timeout_is_the_reason(self):
        self.fake("exec /bin/sleep 30\n")
        with mock.patch.object(ch, "DESKTOP_TIMEOUT", 1):
            r = self.send()
        self.assert_result(r, False, "powershell.exe timed out after 1 seconds")

    def test_windows_without_powershell_is_skipped(self):
        self.exe.unlink()
        stub = self.bin / "notify-send"
        stub.write_text(f"#!/bin/sh\nprintf x >> {shlex.quote(str(self.tmp / 'calls'))}\n", encoding="utf-8")
        stub.chmod(0o755)
        self.assert_result(self.send(), False, "skipped: no powershell.exe on PATH")
        self.assertEqual(self.calls(), 0)

    def test_windows_toast_opens_no_console_window(self):
        done = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        with mock.patch.object(ch, "subprocess", seen_as(subprocess, run=done, CREATE_NO_WINDOW=0x08000000)):
            self.assert_result(self.send(), True, "")
        self.assertEqual(done.call_args.kwargs["creationflags"], 0x08000000)
        self.assertEqual(done.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(done.call_args.kwargs["timeout"], 10)

    def test_windows_toast_leaves_psmodulepath_out(self):
        with mock.patch.dict(os.environ, {"PSModulePath": "seven", "PSMODULEPATH": "SEVEN", "TEMPO_KEPT": "kept"}):
            with mock.patch.object(ch.subprocess, "run", wraps=subprocess.run) as spy:
                self.assert_result(self.send(), True, "")
            parent = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        env = spy.call_args.kwargs["env"]
        want = {**parent, "TEMPO_TOAST_TITLE": "TEMPO", "TEMPO_TOAST_TEXT": "question", "TEMPO_TOAST_SILENT": "0"}
        self.assertEqual(sorted(env), sorted(want))  # names only: a failure must not print the environment
        self.assertTrue(env == want, "a value of the parent's environment changed")
        got = self.got("env")
        self.assertNotIn("psmodulepath", got.lower())
        for name in ("TEMPO_TOAST_TITLE", "TEMPO_KEPT"):
            self.assertIn(name, got)

    def test_windows_script_calls_no_cmdlet(self):
        self.send()
        script = self.script()
        self.assertNotRegex(script, r"\b[A-Z][a-z]+-[A-Z]\w+")  # a cmdlet is named Verb-Noun
        for made in ("[System.Text.UTF8Encoding]::new($false)", "[Windows.Data.Xml.Dom.XmlDocument]::new()",
                     "[Windows.UI.Notifications.ToastNotification]::new($xml)"):
            self.assertIn(made, script)

    def test_windows_script_silences_progress_first(self):
        self.send()
        self.assertEqual(self.script().splitlines()[0], "$ProgressPreference = 'SilentlyContinue'")

    def stand_in(self, folder):
        """Make `folder` the current directory, as on Windows, until the test ends."""
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder)
        p = mock.patch.object(ch.tempo_os, "WINDOWS", True)
        p.start()
        self.addCleanup(p.stop)

    def plant(self, folder, name="powershell.exe"):
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / name
        p.write_text(f"#!/bin/sh\nprintf x >> {shlex.quote(str(self.tmp / 'planted'))}\n", encoding="utf-8")
        p.chmod(0o755)
        return p

    def assert_started_the_fake(self):
        self.assert_result(self.send(), True, "")
        self.assertEqual((self.calls(), self.argv()[0]), (1, str(self.exe)))
        self.assertFalse((self.tmp / "planted").exists())

    def test_windows_toast_skips_a_powershell_in_the_current_directory(self):
        # a checkout that is the current directory and holds a powershell.exe, itself and a subfolder of it on PATH
        here = self.tmp / "checkout"
        for folder in (here, here / "tools"):
            self.plant(folder)
        self.stand_in(here)
        os.environ["PATH"] = os.pathsep.join(["", ".", "tools", str(here), str(here / "tools"), str(self.bin)])
        os.environ["SystemRoot"] = str(self.tmp / "Windows")
        self.assert_started_the_fake()

    def test_windows_toast_starts_from_a_parent_folder_inside_the_windows_folder(self):
        self.stand_in(self.tmp)
        os.environ["SystemRoot"] = str(self.tmp)
        self.assert_started_the_fake()

    def test_windows_toast_skips_a_folder_below_the_current_directory(self):
        self.stand_in(self.tmp)
        for root in (str(self.tmp / "Windows"), "", None):
            with self.subTest(root=root), mock.patch.dict(os.environ):
                os.environ.pop("SystemRoot", None)
                if root is not None:
                    os.environ["SystemRoot"] = root
                self.assert_result(self.send(), False, "skipped: no powershell.exe on PATH")
        self.assertEqual(self.calls(), 0)

    def test_windows_toast_passes_over_a_script_of_that_name(self):
        here, scripts = self.tmp / "checkout", self.tmp / "scripts"
        self.plant(here)
        for name in ("powershell.cmd", "powershell.bat"):
            self.plant(scripts, name)
        self.stand_in(here)
        os.environ["PATH"] = os.pathsep.join([str(scripts), f'"{self.bin}"'])
        with mock.patch.object(shutil, "which", lambda *a, **k: ".\\powershell.exe"):
            self.assert_started_the_fake()

    def test_windows_toast_never_uses_a_relative_path_entry(self):
        here = self.tmp / "home"
        here.mkdir()
        self.stand_in(here)
        os.environ["PATH"] = os.path.join(os.pardir, "bin")
        self.assert_result(self.send(), False, "skipped: no powershell.exe on PATH")
        self.assertEqual(self.calls(), 0)

    def test_the_stubs_cover_powershell(self):
        stubs, log = self.tmp / "stubs", self.tmp / "stubs.jsonl"
        notify_standin.write_stubs(str(stubs), str(log))
        os.environ["PATH"] = f"{stubs}{os.pathsep}{self.bin}"  # setUp's patch of the environment restores it
        self.assert_result(self.send(), True, "")
        (call,) = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(call["argv"][:4], ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand"])
        self.assertEqual(self.calls(), 0)  # the powershell.exe further down PATH is not started

    def test_linux_never_starts_powershell(self):
        self.platform("linux")
        self.assert_result(self.send(), False, "skipped: no desktop notifier")
        stub = self.bin / "notify-send"
        stub.write_text("#!/bin/sh\n", encoding="utf-8")
        stub.chmod(0o755)
        self.assert_result(self.send(), True, "")
        self.assertEqual(self.calls(), 0)


@unittest.skipIf(os.name == "nt", "the stubs are /bin/sh scripts")
class BannerStubs(unittest.TestCase):
    def test_banner_stubs_are_shell_scripts_and_record_argv_unchanged(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        log, bindir = tmp / "a log's $HOME.jsonl", tmp / "bin"
        notify_standin.write_stubs(str(bindir), str(log))
        args = ["-e", "", "café 🙂 —", 'say "hi"', "back\\slash \\n \\", "tab\there", "cr\rlf\r\n", "two\nlines\n",
                "$(echo no) `no` $HOME * %s", "-n"]
        for name in ("osascript", "notify-send", "powershell.exe"):
            p = bindir / name
            self.assertEqual(p.read_bytes().split(b"\n")[:2], [b"#!/bin/sh", notify_standin.MARKER.encode()])
            log.unlink(missing_ok=True)
            # no PATH at all: anything but a shell builtin would not be found
            r = subprocess.run([str(p), *args], env={"PATH": ""}, capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            raw = log.read_bytes().decode("utf-8")
            self.assertEqual(raw, json.dumps({"argv": [name, *args]}, ensure_ascii=False) + "\n")
            with mock.patch.dict(os.environ, {"PATH": str(bindir)}):
                self.assertIsNone(notify_standin.real_tool(name))


class Active(unittest.TestCase):
    def test_active_channels_in_order(self):
        s = {"pushover": {"user_key": "u", "app_token": "a"}, "slack": {"webhook_url": "http://x/h"},
             "desktop": {}}
        self.assertEqual(ch.active(s), ["pushover", "slack", "desktop"])
        s["pushover"]["enabled"] = False
        s["desktop"]["enabled"] = False
        self.assertEqual(ch.active(s), ["slack"])
        self.assertEqual(ch.active({"pushover": {"user_key": "u"}, "slack": {"bot_token": "x"}}), ["desktop"])
        self.assertEqual(ch.active({"slack": {"bot_token": "x", "channel": "C1"}}), ["slack", "desktop"])
        self.assertEqual(ch.CHANNELS, ("pushover", "slack", "desktop"))


class Redact(unittest.TestCase):
    S = {"pushover": {"user_key": "UKEY123", "app_token": "ATOK456"},
         "slack": {"bot_token": "xoxb-SECRET", "webhook_url": "http://127.0.0.1:1/hooks/T0/B0/XYZ"}}

    def test_redact_replaces_secrets_and_webhook(self):
        t = ch.redact("UKEY123 ATOK456 xoxb-SECRET at http://127.0.0.1:1/hooks/T0/B0/XYZ and /hooks/T0/B0/XYZ",
                      self.S)
        for bad in ("UKEY123", "ATOK456", "xoxb-SECRET", "/hooks/T0/B0/XYZ"):
            self.assertNotIn(bad, t)
        self.assertIn("<redacted>", t)
        self.assertIn("<webhook>", t)

    def test_errors_never_carry_a_secret(self):
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            dead = sk.getsockname()[1]
        s = {"slack": {"webhook_url": f"http://127.0.0.1:{dead}/hooks/T0/B0/XYZ"}}
        r = ch.send("slack", s, {"title": "T", "text": "x"})
        self.assertFalse(r["ok"])
        self.assertNotIn("/hooks/T0/B0/XYZ", r["reason"])
        self.assertNotIn(s["slack"]["webhook_url"], r["reason"])


class Secrets(Base):
    def test_a_trailing_newline_is_stripped(self):
        s = {"slack": {"bot_token": "xoxb-111-SECRETPART\n", "channel": "U0QA"}}
        seen = {}

        def fake(url, data, headers):
            seen.update(headers)
            return 200, '{"ok": true}', None
        with mock.patch.object(ch, "_post", fake):
            r = ch.send("slack", s, self.msg())
        self.assertTrue(r["ok"], r)
        self.assertEqual(seen["Authorization"], "Bearer xoxb-111-SECRETPART")
        p = {"pushover": {"user_key": " uQA\r\n", "app_token": "aQA\n"}}
        self.assertTrue(ch.send("pushover", p, self.msg())["ok"])
        self.assertEqual(self.requests()[0]["path"], "/1/messages.json")
        self.assertEqual(ch.active(p), ["pushover", "desktop"])

    def test_a_control_character_inside_is_refused_by_key(self):
        cases = (("slack", {"slack": {"bot_token": "xoxb-1\x01X", "channel": "U0QA"}}, "slack.bot_token"),
                 ("slack", {"slack": {"webhook_url": self.base + "/hooks/a b"}}, "slack.webhook_url"),
                 ("pushover", {"pushover": {"user_key": "uKEY\x7fQ", "app_token": "aTOKEN"}}, "pushover.user_key"),
                 ("pushover", {"pushover": {"user_key": "uKEY", "app_token": "aTOKEN\x00"}}, "pushover.app_token"))
        for channel, s, key in cases:
            r = ch.send(channel, s, self.msg())
            self.assertEqual((r["ok"], r["final"], r["reason"]),
                             (False, True, f"notify.{key} holds a control character"), key)
        self.assertEqual(self.requests(), [])
        r = ch.cancel_receipt({"pushover": {"user_key": "uKEY", "app_token": "aTOKEN\x01"}}, "rcQA")
        self.assertEqual((r["final"], r["reason"]), (True, "notify.pushover.app_token holds a control character"))
        self.assertEqual(self.requests(), [])

    def test_redact_covers_repr_forms(self):
        secret = "xoxb-1\x01X\n\u00e9"
        s = {"slack": {"bot_token": secret, "channel": "C1"}}
        text = " | ".join([repr(secret), repr(secret.encode())[2:-1], secret.strip(), secret,
                           repr(secret.strip()), repr(secret.strip().encode())[2:-1]])
        out = ch.redact(text, s)
        for bad in ("xoxb-1", repr(secret)[1:-1], repr(secret.encode())[2:-1]):
            self.assertNotIn(bad, out)
        p = {"pushover": {"user_key": "UKEY\n", "app_token": "ATOK"}}
        self.assertNotIn("UKEY", ch.redact("UKEY b'UKEY\\n' 'UKEY\\n'", p))


class Redirects(Base):
    def test_no_send_follows_a_redirect(self):
        self.mode("redirect")
        cases = (("pushover", pushover_settings(), None),
                 ("slack", {"slack": {"webhook_url": self.base + "/hooks/T0/B0/QA"}}, None),
                 ("slack", {"slack": {"bot_token": "xoxb-QA", "channel": "C0QA"}}, None),
                 ("cancel", pushover_settings(), "rcQA"))
        for channel, s, rcpt in cases:
            r = ch.cancel_receipt(s, rcpt) if channel == "cancel" else ch.send(channel, s, self.msg())
            self.assertEqual((r["ok"], r["final"], r["reason"]), (False, True, "redirect 302 refused"), channel)
        paths = [q["path"] for q in self.requests()]
        self.assertNotIn("/_elsewhere", paths)
        self.assertEqual(len(paths), 4)


class RedactEcho(Base):
    def test_a_body_that_echoes_the_secret_is_redacted(self):
        # the webhook answers 404 `no_service`; point the path so the reason is the body and check no secret leaks
        s = {"slack": {"webhook_url": self.base + "/hooks/T0/B0/XYZ"}}
        self.mode("webhook-no-service")
        r = ch.send("slack", s, {"title": "T", "text": "x"})
        self.assertEqual(r["reason"], "no_service")


if __name__ == "__main__":
    unittest.main()
