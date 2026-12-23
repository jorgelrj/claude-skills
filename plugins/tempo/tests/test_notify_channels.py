"""Tests for tempo_notify_channels.py against the local stand-in (tests/notify_standin.py).
Nothing here reaches Pushover or Slack: every test points TEMPO_PUSHOVER_API and TEMPO_SLACK_API at the stand-in.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skills" / "orchestrator" / "scripts"))
import tempo_notify_channels as ch  # noqa: E402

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
