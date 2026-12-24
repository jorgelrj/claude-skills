#!/usr/bin/env python3
"""Local stand-in for Pushover and Slack, a dev fixture for the notifier tests and QA.

  python3 notify_standin.py --port <n|0> --log <jsonl> [--mode <mode>]
      prints `STANDIN READY <port>` once listening (--port 0 picks a free port)
  python3 notify_standin.py --write-stubs <bin> --log <jsonl>
      writes executable `osascript`, `notify-send`, `powershell.exe` and `claude` stubs; the first three append
      {"argv": [...]} to the log. Those three are /bin/sh scripts that use builtins only: starting a Python interpreter
      could outlast the notifier's timeout on a loaded machine. With <bin> first on PATH no send reaches the machine's
      own powershell.exe: on Windows the stub is found first and cannot start, so the send fails and no toast shows.
      The `claude` stub is a headless fleet worker: its first run claims and inits a task in the repo it runs in, writes
      a sample esc-1.md and runs `tempo_state.py wait` on it, then exits (the fleet shows WAITING); a later run
      clears the wait and exits at once without finishing the task (the fleet marks it STALLED: the session ended;
      a headless run that sleeps counts as working, so it never stalls). It counts its runs in <bin>/claude-runs.

Paths: /1/messages.json and /1/receipts/<r>/cancel.json (Pushover), /api/chat.postMessage (Slack bot),
anything else (e.g. /hooks/T0/B0/QA) is a Slack webhook; mode `redirect` answers every endpoint 302 to
/_elsewhere, which logs whatever it gets. POST /_mode with {"mode": m, "only": prefix|null}
switches the mode, for every path or only the paths starting with `only`.
Each request appends one JSON line {at, method, path, headers, form, json, body, mode}; the Authorization
header is logged as `Bearer <redacted>` and the form fields token and user as `<redacted>`.
"""
import argparse
import json
import os
import shlex
import shutil
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MODES = ("ok", "pushover-4xx", "http-500", "http-429", "slow", "slack-not-in-channel",
         "slack-invalid-auth", "webhook-no-service", "redirect")
STATE = {"mode": "ok", "only": None}
LOCK = threading.Lock()
LOG = None
SLOW_SECONDS = 15


def kind(path):
    if path.startswith("/1/"):
        return "pushover"
    if path.startswith("/api/"):
        return "slack"
    return "webhook"


def effective_mode(path):
    mode, only = STATE["mode"], STATE["only"]
    if path == "/_elsewhere":
        return "ok"
    if only and not path.startswith(only):
        return "ok"
    applies = {"pushover-4xx": "pushover", "slack-not-in-channel": "slack",
               "slack-invalid-auth": "slack", "webhook-no-service": "webhook"}
    if mode in applies and applies[mode] != kind(path):
        return "ok"
    return mode


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def reply(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(404, "not found", "text/plain")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace") if n else ""
        path = urlsplit(self.path).path
        if path == "/_mode":
            try:
                req = json.loads(raw)
                if req.get("mode") not in MODES:
                    raise ValueError("unknown mode")
            except ValueError as e:
                return self.reply(400, {"error": str(e)})
            with LOCK:
                STATE["mode"], STATE["only"] = req["mode"], req.get("only")
            return self.reply(200, {"ok": True})
        ctype = self.headers.get("Content-Type", "")
        form, js = None, None
        if "application/x-www-form-urlencoded" in ctype:
            form = {k: (v[0] if len(v) == 1 else v) for k, v in parse_qs(raw, keep_blank_values=True).items()}
            for k in ("token", "user"):
                if k in form:
                    form[k] = "<redacted>"
        elif "json" in ctype:
            try:
                js = json.loads(raw)
            except ValueError:
                js = None
        headers = {k: v for k, v in self.headers.items()}
        for k in list(headers):
            if k.lower() == "authorization":
                headers[k] = "Bearer <redacted>"
        mode = effective_mode(path)
        body_log = raw
        if form is not None:
            body_log = "&".join(f"{k}={v}" for k, v in form.items() if isinstance(v, str))
        entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "method": "POST", "path": path, "headers": headers,
                 "form": form, "json": js, "body": body_log, "mode": mode}
        with LOCK:
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        self.answer(path, mode, raw, ctype)

    def answer(self, path, mode, raw, ctype):
        k = kind(path)
        if mode == "redirect":
            return self.reply(302, "moved", "text/plain", extra={"Location": "/_elsewhere"})
        if mode == "http-500":
            return self.reply(500, {"error": "server error"})
        if mode == "http-429":
            return self.reply(429, {"error": "rate limited"}, extra={"Retry-After": "1"})
        if mode == "slow":
            time.sleep(SLOW_SECONDS)
        if mode == "pushover-4xx":
            return self.reply(400, {"status": 0, "errors": ["user key is invalid"]})
        if mode == "slack-not-in-channel":
            return self.reply(200, {"ok": False, "error": "not_in_channel"})
        if mode == "slack-invalid-auth":
            return self.reply(200, {"ok": False, "error": "invalid_auth"})
        if mode == "webhook-no-service":
            return self.reply(404, "no_service", "text/plain")
        if k == "pushover":
            if "/receipts/" in path:
                return self.reply(200, {"status": 1})
            fields = parse_qs(raw)
            out = {"status": 1, "request": "rQA"}
            if (fields.get("priority") or [""])[0] == "2":
                out["receipt"] = "rcQA"
            return self.reply(200, out)
        if k == "slack":
            return self.reply(200, {"ok": True, "channel": "D0QA", "ts": "1.1"})
        return self.reply(200, "ok", "text/plain")


MARKER = "# tempo-standin stub"


def real_tool(name):
    """The path of the real `name` on PATH, or None when there is none or the first one is a stub written here."""
    path = shutil.which(name)
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            head = f.read(512)
    except OSError:
        return path
    return None if b"tempo-standin" in head else path


# Builtins only. The record is the line json.dumps(..., ensure_ascii=False) would write, for the characters a message
# can hold: backslash, quote, tab, CR and newline are escaped, everything else is written as it is.
BANNER_STUB = r'''#!/bin/sh
@MARKER@
esc() {
  out=
  while case $s in *"$1"*) true ;; *) false ;; esac; do
    out=$out${s%%"$1"*}$2
    s=${s#*"$1"}
  done
  s=$out$s
}
line='{"argv": ["@NAME@"'
for s do
  esc '\' '\\'
  esc '"' '\"'
  esc '@TAB@' '\t'
  esc '@CR@' '\r'
  esc '@LF@' '\n'
  line="$line, \"$s\""
done
printf '%s\n' "$line]}" >> @LOG@
'''


def write_stubs(bindir, log):
    os.makedirs(bindir, exist_ok=True)
    for name in ("osascript", "notify-send", "powershell.exe"):
        p = os.path.join(bindir, name)
        script = BANNER_STUB
        for key, value in (("MARKER", MARKER), ("NAME", name), ("TAB", "\t"), ("CR", "\r"), ("LF", "\n"),
                           ("LOG", shlex.quote(str(log)))):  # LOG last: a path is not to be replaced in
            script = script.replace(f"@{key}@", value)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(script)
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


CLAUDE_STUB = r'''#!{py}
# tempo-standin stub
import json, os, subprocess, sys, time
RUNS = os.path.join({bindir!r}, "claude-runs")
n = int(open(RUNS).read()) if os.path.exists(RUNS) else 0
open(RUNS, "w").write(str(n + 1))
def out(o):
    print(json.dumps(o), flush=True)
def st(*a):
    return subprocess.run([sys.executable, {state!r}] + list(a), capture_output=True, text=True, check=True).stdout
out({{"type": "system", "subtype": "init", "session_id": "s"}})
if n == 0:
    tid = st("claim", ".tempo").split("TASK: ")[1].split()[0]
    td = os.path.join(".tempo", tid)
    st("init", td, "--task", tid, "--flow", "FEATURE", "--title", "t", "--base-branch", "main", "--base-commit", "abc")
    open(os.path.join(td, "esc-1.md"), "w").write(
        "# Escalation\n\n## 1. Question\n\nWhich of the two ways should the thing take?\n\n"
        "## 4. Options\n\n- (a) the short way\n- (b) the long way\n\n## 5. Recommendation\n\n(a): it is short.\n")
    st("wait", td, "esc-1.md")
    out({{"type": "result", "is_error": False, "num_turns": 1, "total_cost_usd": 0.01}})
else:
    td = [os.path.join(".tempo", x) for x in os.listdir(".tempo") if os.path.exists(os.path.join(".tempo", x, "state.json"))][0]
    st("wait", td, "--clear")
    out({{"type": "result", "is_error": False, "num_turns": 1, "total_cost_usd": 0.01}})
'''


def write_claude_stub(bindir):
    state = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "skills", "orchestrator", "scripts",
                         "tempo_state.py")
    p = os.path.join(bindir, "claude")
    with open(p, "w", encoding="utf-8") as f:
        f.write(CLAUDE_STUB.format(py=sys.executable, bindir=os.path.abspath(bindir), state=os.path.abspath(state)))
    os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--log", required=True)
    ap.add_argument("--mode", default="ok", choices=MODES)
    ap.add_argument("--write-stubs", metavar="BIN")
    a = ap.parse_args()
    LOG = a.log
    if a.write_stubs:
        write_stubs(a.write_stubs, a.log)
        write_claude_stub(a.write_stubs)
        return 0
    STATE["mode"] = a.mode
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    srv.daemon_threads = True
    print(f"STANDIN READY {srv.server_address[1]}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
