#!/usr/bin/env python3
"""TEMPO notification channel adapters: Pushover, Slack (webhook and bot) and the desktop banner (a toast on Windows).
Standard library only. Nothing here raises to the caller: every send returns a Result.

Result = {"ok": bool, "final": bool, "reason": str, "receipt": str | None}
  `reason` is "" when ok. `final` true means the failure is not retried (a 4xx, Slack ok:false, no notifier);
  false means a retryable class (no network, timeout, 5xx, 429).

Functions:
  CHANNELS                        ("pushover", "slack", "desktop")
  active(settings)                the active channels, in CHANNELS order. `settings` is the merged `notify` block.
  send(channel, settings, msg)    send msg = {title, text, priority, sound, silent[, retry, expire]} on one channel.
  cancel_receipt(settings, rcpt)  cancel a Pushover emergency receipt.
  label(channel, settings)        display name: pushover | slack (webhook) | slack (bot, DM to U..) |
                                  slack (bot, channel C..) | desktop
  hint(reason)                    the fix hint for a Slack error code in `reason`, else "".
  redact(text, settings)          each secret -> <redacted> (raw, stripped, repr and bytes-repr forms), the webhook
                                  URL (and its path) -> <webhook>.

A secret is used stripped of surrounding whitespace; one holding a space or control character inside is refused
(final, `notify.<section>.<key> holds a control character`). No request follows a redirect (`redirect <n> refused`).

Base URLs are read at each call: TEMPO_PUSHOVER_API (default https://api.pushover.net) and
TEMPO_SLACK_API (default https://slack.com/api). The webhook URL is its own setting.
"""
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

import tempo_os

CHANNELS = ("pushover", "slack", "desktop")
TIMEOUT = 10
DESKTOP_TIMEOUT = 10

HINTS = {
    "not_in_channel": "invite the bot: /invite @<app>",
    "channel_not_found": "check slack.channel: a member ID U… for a DM, a channel ID C… for a channel",
    "invalid_auth": "check slack.bot_token: copy the xoxb- token from OAuth & Permissions",
    "missing_scope": "add chat:write (and chat:write.public for a channel the bot has not joined), "
                     "then reinstall the app",
    "no_service": "the webhook was removed: create a new one under Incoming Webhooks",
}


def _sec(settings, name):
    v = (settings or {}).get(name)
    return v if isinstance(v, dict) else {}


def _set(v):
    return v is not None and str(v).strip() != ""


SECRET_KEYS = (("pushover", "user_key"), ("pushover", "app_token"), ("slack", "webhook_url"),
               ("slack", "bot_token"))


def _bad_char(v):
    return any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in v)


def _clean(settings, pairs):
    """(settings with each listed secret stripped, None) or (None, a final Result refusing the first secret
    that holds a space or control character inside, naming its key and not its value)."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in (settings or {}).items()}
    for sect, key in pairs:
        v = _sec(out, sect).get(key)
        if v is None:
            continue
        v = str(v).strip()
        if _bad_char(v):
            return None, _result(False, True, f"notify.{sect}.{key} holds a control character")
        out[sect][key] = v
    return out, None


def slack_mode(settings):
    s = _sec(settings, "slack")
    if _set(s.get("bot_token")) and _set(s.get("channel")):
        return "bot"
    if _set(s.get("webhook_url")):
        return "webhook"
    return None


def active(settings):
    out = []
    p, s, d = (_sec(settings, n) for n in CHANNELS)
    if p.get("enabled") is not False and _set(p.get("user_key")) and _set(p.get("app_token")):
        out.append("pushover")
    if s.get("enabled") is not False and slack_mode(settings):
        out.append("slack")
    if d.get("enabled") is not False:
        out.append("desktop")
    return out


def label(channel, settings):
    if channel == "slack":
        mode = slack_mode(settings)
        dest = _sec(settings, "slack").get("destination")
        tail = f", destination {dest}" if _set(dest) else ""
        if mode == "bot":
            target = str(_sec(settings, "slack")["channel"])
            return f"slack (bot, DM to {target}{tail})" if target[:1] in ("U", "W") else f"slack (bot, channel {target}{tail})"
        return f"slack (webhook{tail})"
    return channel


def hint(reason):
    for code, text in HINTS.items():
        if code in (reason or ""):
            return text
    return ""


def redact(text, settings):
    text = str(text)

    def forms(v):
        v = str(v)
        out = set()
        for x in (v, v.strip()):
            out.update((x, repr(x)[1:-1], repr(x.encode())[2:-1]))
        return {f for f in out if f.strip()}

    todo = []
    for sect, key in SECRET_KEYS:
        v = _sec(settings, sect).get(key)
        if not _set(v):
            continue
        if key == "webhook_url":
            for f in forms(v):
                todo.append((f, "<webhook>"))
                path = urllib.parse.urlsplit(f).path
                if len(path) > 1:
                    todo.append((path, "<webhook>"))
        else:
            todo.extend((f, "<redacted>") for f in forms(v))
    for f, to in sorted(todo, key=lambda t: -len(t[0])):
        text = text.replace(f, to)
    return text


def _result(ok, final, reason="", receipt=None):
    return {"ok": ok, "final": final, "reason": reason, "receipt": receipt}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: the secrets in the request belong to one host."""

    def redirect_request(self, *a, **kw):
        return None


def _post(url, data, headers):
    """One POST. Returns (code, body, None), or (None, None, Result) for a transport failure or a redirect."""
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as r:
            return r.status, r.read().decode("utf-8", "replace"), None
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            return None, None, _result(False, True, f"redirect {e.code} refused")
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        return e.code, body, None
    except (TimeoutError, socket.timeout):
        return None, None, _result(False, False, "timeout")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            return None, None, _result(False, False, "timeout")
        return None, None, _result(False, False, f"no network: {e.reason}")
    except Exception as e:  # never raise to the caller
        return None, None, _result(False, False, f"no network: {e}")


def _http_class(code, body, final_reason):
    """The Result for a non-2xx answer; `final_reason(body)` gives the reason of a final 4xx."""
    if code == 429:
        return _result(False, False, "rate limited")
    if code >= 500:
        return _result(False, False, f"server error {code}")
    return _result(False, True, final_reason(body) or f"HTTP {code}")


def _json(body):
    try:
        v = json.loads(body)
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def _pushover_base():
    return os.environ.get("TEMPO_PUSHOVER_API") or "https://api.pushover.net"


def _slack_base():
    return os.environ.get("TEMPO_SLACK_API") or "https://slack.com/api"


def _pushover_errors(body):
    errs = _json(body).get("errors")
    return "; ".join(str(e) for e in errs) if isinstance(errs, list) else ""


def _form(fields):
    return urllib.parse.urlencode(fields).encode("utf-8")


def _pushover_call(url, fields):
    code, body, err = _post(url, _form(fields), {"Content-Type": "application/x-www-form-urlencoded"})
    if err:
        return err
    if code == 200:
        j = _json(body)
        if j.get("status") == 1:
            return _result(True, True, "", j.get("receipt"))
        return _result(False, True, _pushover_errors(body) or "unexpected answer")
    return _http_class(code, body, _pushover_errors)


def _send_pushover(settings, msg):
    p = _sec(settings, "pushover")
    prio = msg.get("priority")
    if prio is None:
        prio = p.get("priority")
    prio = 0 if prio is None else int(prio)
    f = {"token": p.get("app_token"), "user": p.get("user_key"),
         "title": str(msg.get("title") or "")[:250], "message": str(msg.get("text") or "")[:1024],
         "priority": prio}
    if msg.get("sound"):
        f["sound"] = msg["sound"]
    if prio == 2:
        f["retry"] = max(30, int(msg.get("retry") or 300))
        f["expire"] = min(10800, int(msg.get("expire") or 3600))
    return _pushover_call(_pushover_base().rstrip("/") + "/1/messages.json", f)


def cancel_receipt(settings, receipt):
    try:
        clean, bad = _clean(settings, (("pushover", "app_token"),))
        if bad:
            return bad
        p = _sec(clean, "pushover")
        url = f"{_pushover_base().rstrip('/')}/1/receipts/{urllib.parse.quote(str(receipt), safe='')}/cancel.json"
        r = _pushover_call(url, {"token": p.get("app_token")})
        r["receipt"] = None
    except Exception as e:
        r = _result(False, False, f"no network: {e}")
    r["reason"] = redact(r["reason"], settings)
    return r


def _escape(t):
    """Slack control characters: `&` first, then `<` and `>`, so quoted text renders as typed."""
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _slack_text(settings, msg, mention_ok=True):
    s = _sec(settings, "slack")
    body = _escape(str(msg.get("text") or ""))
    title = _escape(str(msg.get("title") or ""))
    text = f"{title}\n{body}" if title and body else (title or body)
    if mention_ok and _set(s.get("mention")):
        text = f"<@{s['mention']}> {text}"
    return text


def _send_slack(settings, msg):
    s = _sec(settings, "slack")
    mode = slack_mode(settings)
    if mode == "bot":
        target = str(s["channel"])
        text = _slack_text(settings, msg, mention_ok=target[:1] in ("C", "G"))
        data = json.dumps({"channel": target, "text": text}).encode("utf-8")
        code, body, err = _post(_slack_base().rstrip("/") + "/chat.postMessage", data,
                                {"Authorization": f"Bearer {s['bot_token']}",
                                 "Content-Type": "application/json; charset=utf-8"})
        if err:
            return err
        if code == 200:
            j = _json(body)
            if j.get("ok") is True:
                return _result(True, True)
            return _result(False, True, str(j.get("error") or "unexpected answer"))
        return _http_class(code, body, lambda b: str(_json(b).get("error") or ""))
    if mode == "webhook":
        data = json.dumps({"text": _slack_text(settings, msg)}).encode("utf-8")
        code, body, err = _post(str(s["webhook_url"]), data, {"Content-Type": "application/json; charset=utf-8"})
        if err:
            return err
        if code == 200 and body.strip() == "ok":
            return _result(True, True)
        if code == 200:
            return _result(False, True, body.strip()[:200] or "unexpected answer")
        return _http_class(code, body, lambda b: b.strip()[:200])
    return _result(False, True, "skipped: slack is not set up")


def run(cmd, timeout=60, **kw):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def _applescript(s):
    """An AppleScript string literal: only backslash and double quote are escaped (it reads no \\u escapes)."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# The toast of native Windows, run by Windows PowerShell 5.1. The message is never part of the script: it arrives in
# TEMPO_TOAST_* environment variables. The application id is Windows PowerShell's own, registered already, so nothing
# is installed and the toast shows under that name. It calls no cmdlet, so no module has to load, and it silences
# progress first, so that no progress record lands on stderr ahead of the error.
_TOAST_SCRIPT = r"""$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch {}
$ErrorActionPreference = 'Stop'
try {
    $null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
    $null = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime]
    $null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
    $title = [System.Security.SecurityElement]::Escape($env:TEMPO_TOAST_TITLE)
    $text = [System.Security.SecurityElement]::Escape($env:TEMPO_TOAST_TEXT)
    $audio = ''
    if ($env:TEMPO_TOAST_SILENT -eq '1') { $audio = '<audio silent="true"/>' }
    $xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
    $xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text>' + $title + '</text><text>' + $text + '</text></binding></visual>' + $audio + '</toast>')
    $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($toast)
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""

# Everything XML 1.0 refuses; a NUL would also stop the process from starting.
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _notifier_result(r):
    if r.returncode == 0:
        return _result(True, True)
    return _result(False, True, (r.stderr or "").strip()[:200] or f"notifier exit {r.returncode}")


def _inside(path, folder):
    there, here = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    return there == here or there.startswith(os.path.join(here, ""))


def _find_powershell():
    """The first file named powershell.exe in an absolute PATH entry, else None. An entry that is the current
    directory or lies in it is passed over, since a checkout could plant the file there; one under the Windows folder
    is not, because Task Scheduler and an administrator terminal start above PowerShell's own folder."""
    windows = os.environ.get("SystemRoot") or ""
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip('"')
        if not os.path.isabs(entry):
            continue
        if tempo_os.inside_cwd(entry) and not (os.path.isabs(windows) and _inside(entry, windows)):
            continue
        exe = os.path.join(entry, "powershell.exe")
        if os.path.isfile(exe):
            return exe
    return None


def _send_toast(title, text, silent):
    exe = _find_powershell()
    if not exe:
        return _result(False, True, "skipped: no powershell.exe on PATH")
    encoded = base64.b64encode(_TOAST_SCRIPT.encode("utf-16-le")).decode("ascii")
    # A PowerShell 7 parent leaves a PSModulePath that Windows PowerShell cannot load its own modules from.
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env.update(TEMPO_TOAST_TITLE=_NOT_XML.sub("", title), TEMPO_TOAST_TEXT=_NOT_XML.sub("", text),
               TEMPO_TOAST_SILENT="1" if silent else "0")
    # Not run(): its timeout reason is the whole command, and the cut to 200 characters would drop "timed out".
    try:
        r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=DESKTOP_TIMEOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return _result(False, True, f"powershell.exe timed out after {DESKTOP_TIMEOUT} seconds")
    except OSError as e:
        return _result(False, True, str(e)[:200])
    return _notifier_result(r)


def _send_desktop(settings, msg):
    title = str(msg.get("title") or "")[:240]
    text = str(msg.get("text") or "")[:240]
    if sys.platform == "darwin" and shutil.which("osascript"):
        script = f"display notification {_applescript(text)} with title {_applescript(title)}"
        if not msg.get("silent"):
            script += ' sound name "Glass"'
        cmd = ["osascript", "-e", script]
    elif sys.platform == "win32":
        return _send_toast(title, text, msg.get("silent"))
    elif shutil.which("notify-send"):
        cmd = ["notify-send", "--", title, text]
    else:
        return _result(False, True, "skipped: no desktop notifier")
    return _notifier_result(run(cmd, timeout=DESKTOP_TIMEOUT))


def send(channel, settings, msg):
    try:
        pairs = {"pushover": SECRET_KEYS[0:2], "slack": SECRET_KEYS[2:4]}.get(channel, ())
        clean, bad = _clean(settings, pairs)
        if bad:
            r = bad
        elif channel == "pushover":
            r = _send_pushover(clean, msg)
        elif channel == "slack":
            r = _send_slack(clean, msg)
        elif channel == "desktop":
            r = _send_desktop(settings, msg)
        else:
            r = _result(False, True, f"unknown channel {channel}")
    except Exception as e:  # never raise to the caller
        r = _result(False, False, f"no network: {e}")
    r["reason"] = redact(r["reason"], settings)
    return r
