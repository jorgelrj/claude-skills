"""Tests for tempo_fleet.py (the fleet: several TEMPO tasks at once, one Claude Code session each) against a fake
`hc`, a fake `herdr-app`, a fake `tmux` and a fake `claude` on PATH. Nothing here starts a real session, opens a real
Herdr space or touches a real terminal.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders, with TEMPO_CACHE pointed at one.

The fakes keep their state in JSON files under $FAKE: hc.json (terminals, sends, `down`, `label_fails`), herdr.json
(spaces; the window answers only with `up`, so by default workers fall back to `hc run --bg`), tmux.json (sessions,
`absent`), claude-scenarios.json (what each headless run does, in order) and claude-calls.jsonl (each run's argv and
fleet env). A headless "worker" drives the real tempo_state.py, so the task folder it leaves is the real thing.
"""
import contextlib
import io
import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(1, str(PLUGIN / "tests"))  # notify_standin, when run as `tests.test_fleet`
import tempo_fleet  # noqa: E402
import tempo_procs  # noqa: E402
from test_campaign import hand_session, no_environment, worker_args  # noqa: E402
from session_owner import register  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _inproc  # noqa: E402
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

PY = sys.executable

def put(path, text):
    """Write a fake's state file in one step. `write_text` empties it first, and a fake that the supervisor runs in that
    moment fails, which the fleet reads as a session that is gone or not ours."""
    part = path.with_name(path.name + ".part")
    part.write_text(text)
    os.replace(part, path)


HC = r'''#!PY
import json, os, sys
d = os.environ["FAKE"]
f = os.path.join(d, "hc.json")
s = json.load(open(f)) if os.path.exists(f) else {"next": 1, "terms": {}, "sent": [], "down": False}
a = sys.argv[1:]
open(os.path.join(d, "hc-calls.txt"), "a").write(json.dumps(a) + "\n")
def dump(data, path):  # whole or not at all: another fake may read it now
    json.dump(data, open(path + str(os.getpid()), "w")); os.replace(path + str(os.getpid()), path)
def save():
    dump(s, f)
def term(t):
    if t not in s["terms"]:
        sys.stderr.write(json.dumps({"error": {"kind": "not_found"}})); sys.exit(3)
    return s["terms"][t]
if a[:2] == ["server", "status"]:
    sys.exit(1 if s.get("down") else 0)
if s.get("flaky") and a[0] in ("get", "read", "send", "wait", "kill", "rm"):  # the server fails for a moment
    sys.stderr.write(json.dumps({"error": {"kind": "io", "message": "server busy"}})); sys.exit(1)
if a[0] == "run":
    i, opts, labels = 1, {}, {}
    while i < len(a) and a[i] != "--":
        if a[i] in ("--name", "--cwd"):
            opts[a[i]] = a[i + 1]; i += 2
        elif a[i] == "--label":
            k, v = a[i + 1].split("=", 1); labels[k] = v; i += 2
        else:
            opts[a[i]] = True; i += 1
    t = "t%d" % s["next"]; s["next"] += 1
    s["terms"][t] = {"address": t, "name": opts.get("--name"), "cwd": opts.get("--cwd"), "labels": labels,
                     "argv": a[i + 1:], "opts": sorted(opts), "state": "live", "status": "working", "turn": 1, "screen": ""}
    save(); print(json.dumps({"address": t, "state": "live"})); sys.exit(0)
if a[0] == "ls":
    print(json.dumps([{"address": t, "labels": v.get("labels") or {}} for t, v in s["terms"].items()])); sys.exit(0)
if a[0] == "get":  # hc get --json gives status as an object; hc ls --json gives it as a string
    o = dict(term(a[1])); o["status"] = {"app": "claude-code", "state": o["status"]}
    print(json.dumps(o)); sys.exit(0)
if a[0] == "read":
    print(term(a[1])["screen"]); sys.exit(0)
if a[0] == "send":
    term(a[1]); s["sent"].append([a[1], a[2]]); s["terms"][a[1]]["status"] = "working"; save(); sys.exit(0)
if a[0] == "wait":
    import time; term(a[1]); time.sleep(0.2); sys.exit(0)
if a[0] == "kill":
    term(a[1])["state"] = "finished"; save(); sys.exit(0)
if a[0] == "rm":
    term(a[1]); del s["terms"][a[1]]; save(); sys.exit(0)
if a[0] == "label":
    term(a[1])
    if s.get("label_fails"):
        sys.stderr.write("label failed"); sys.exit(1)
    for kv in a[2:]:
        k, v = kv.split("=", 1); s["terms"][a[1]].setdefault("labels", {})[k] = v
    save(); sys.exit(0)
sys.exit(2)
'''

# The Herdr window. `do space.new {json}` makes a space whose one terminal lands in the fake hc's state (unlabelled,
# as Herdr makes it), and prints {space, tab, terminal}. With the window closed it refuses, as the real one does.
# `ls` lists the open spaces, a space's `extra` terminals as a second tab (one the user opened). `new_fails` makes the
# space and then fails, as a timeout would; `ls_down_after_new` makes every `ls` after a space.new fail.
HERDR = r'''#!PY
import json, os, sys
d = os.environ["FAKE"]
f = os.path.join(d, "herdr.json")
s = json.load(open(f)) if os.path.exists(f) else {"up": False, "spaces": {}, "closed": []}
def dump(data, path):  # whole or not at all: another fake may read it now
    json.dump(data, open(path + str(os.getpid()), "w")); os.replace(path + str(os.getpid()), path)
a = sys.argv[1:]
open(os.path.join(d, "herdr-calls.txt"), "a").write(json.dumps(a) + "\n")
if not s.get("up"):
    sys.stderr.write("herdr-app: Connection refused (is the window open?)"); sys.exit(1)
if a[:1] == ["ls"]:
    if s.get("ls_down"):
        sys.stderr.write("herdr-app: Connection refused"); sys.exit(1)
    out = []
    for sp, v in s["spaces"].items():
        if sp in s["closed"]:
            continue
        tabs = [{"id": "tb1", "terminals": [{"terminal": v["terminal"]}]}]
        if v.get("extra"):
            tabs.append({"id": "tb2", "terminals": [{"terminal": x} for x in v["extra"]]})
        out.append({"id": sp, "name": v["name"], "tabs": tabs})
    print(json.dumps({"spaces": out})); sys.exit(0)
hf = os.path.join(d, "hc.json")
h = json.load(open(hf)) if os.path.exists(hf) else {"next": 1, "terms": {}, "sent": [], "down": False}
if a[:2] == ["do", "space.new"]:
    o = json.loads(a[2])
    t = "t%d" % h["next"]; h["next"] += 1
    sp = "sp%d" % (len(s["spaces"]) + 1)
    h["terms"][t] = {"address": t, "name": None, "cwd": o.get("folder"), "labels": {}, "argv": o.get("argv"),
                     "opts": [], "state": "live", "status": "working", "turn": 1, "screen": ""}
    s["spaces"][sp] = {"name": o.get("name"), "terminal": t, "args": o}
    if s.get("ls_down_after_new"):
        s["ls_down"] = True
    dump(h, hf); dump(s, f)
    if s.get("new_fails"):
        sys.stderr.write("herdr-app: timed out"); sys.exit(1)
    print(json.dumps({"space": sp, "tab": "tb1", "terminal": t})); sys.exit(0)
if a[:2] == ["do", "space.close"]:
    o = json.loads(a[2])
    s["closed"].append(o["id"]); dump(s, f); sys.exit(0)
sys.exit(2)
'''

TMUX = r'''#!PY
import json, os, sys
d = os.environ["FAKE"]
f = os.path.join(d, "tmux.json")
s = json.load(open(f)) if os.path.exists(f) else {"sessions": {}, "sent": [], "absent": False}
a = sys.argv[1:]
open(os.path.join(d, "tmux-calls.txt"), "a").write(json.dumps(a) + "\n")
later = []
if ";" in a:  # chained commands, as tmux takes them
    first, rest = a.index(";"), []
    a, later = a[:first], a[first:]
def dump(data, path):  # whole or not at all: another fake may read it now
    json.dump(data, open(path + str(os.getpid()), "w")); os.replace(path + str(os.getpid()), path)
def save():
    dump(s, f)
def target():
    return a[a.index("-t") + 1].lstrip("=").rstrip(":")
if s.get("absent"):
    sys.exit(127)
if a[0] == "-V":
    print("tmux 3.4"); sys.exit(0)
if a[0] == "has-session":
    sys.exit(0 if target() in s["sessions"] else 1)
if a[0] == "new-session":
    name = a[a.index("-s") + 1]; cwd = a[a.index("-c") + 1]
    argv = [x[:-2] + ";" if x.endswith("\\;") else x for x in a[a.index("-c") + 2:]]
    s["sessions"][name] = {"cwd": cwd, "argv": argv, "opts": {}, "screen": "esc to interrupt"}
    while later:
        cmd, later = later[1:], []
        if ";" in cmd:
            cmd, later = cmd[:cmd.index(";")], cmd[cmd.index(";"):]
        s["sessions"][cmd[cmd.index("-t") + 1].lstrip("=")]["opts"][cmd[-2]] = cmd[-1]
    save(); sys.exit(0)
if a[0] == "set-option":
    s["sessions"][target()]["opts"][a[-2]] = a[-1]; save(); sys.exit(0)
if a[0] == "show-options":
    print(s["sessions"].get(target(), {}).get("opts", {}).get(a[-1], "")); sys.exit(0)
if a[0] == "capture-pane":
    if target() not in s["sessions"]:
        sys.exit(1)
    print(s["sessions"][target()]["screen"]); sys.exit(0)
if a[0] == "send-keys":
    s["sent"].append([target()] + a[a.index("-t") + 2:]); save(); sys.exit(0)
if a[0] == "kill-session":
    s["sessions"].pop(target(), None); save(); sys.exit(0)
sys.exit(2)
'''

# A headless worker. Each run takes the next scenario: limit (refused by the account, resets in a second), waiting
# (claims a task and stops on a question), ci (claims a task and stops at CI-WAIT with a PR), done (claims a task
# and finishes it), resume-done (finishes the fleet's task it finds), work (claims a task, or takes the fleet's, and
# logs a step again and again until a PAUSE: line, then parks with `pause`; the file `finish` ends it), error. A run
# whose message is a /tempo:resume runs `pause --clear` first, as resume does.
CLAUDE = r'''#!PY
import glob, json, os, subprocess, sys, time
d = os.environ["FAKE"]
state = [sys.executable, os.environ["STATE_PY"]]
f = os.path.join(d, "claude-scenarios.json")
sc = json.load(open(f)) if os.path.exists(f) else []
kind = sc.pop(0) if sc else "done"
json.dump(sc, open(f, "w"))
msg = sys.argv[sys.argv.index("-p") + 1] if "-p" in sys.argv else ""
open(os.path.join(d, "claude-calls.jsonl"), "a").write(json.dumps({"argv": sys.argv[1:], "msg": msg, "kind": kind,
    "env": {k: os.environ.get(k) for k in ("TEMPO_FLEET", "TEMPO_FLEET_CI", "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS",
                                           "ENABLE_CLAUDEAI_MCP_SERVERS", "CLAUDE_CODE_DISABLE_ADVISOR_TOOL")}}) + "\n")
def out(o):
    print(json.dumps(o), flush=True)
def st(*a):
    return subprocess.run(state + list(a), capture_output=True, text=True, check=True,
                          env=dict(os.environ, TEMPO_NOTIFY="0")).stdout  # a fake worker starts no detached notifier
def claim():
    tid = st("claim", ".tempo").split("TASK: ")[1].split()[0]
    td = os.path.join(".tempo", tid)
    st("init", td, "--task", tid, "--flow", "FEATURE", "--title", "t", "--base-branch", "main", "--base-commit", "abc")
    return td
def mine():
    for p in glob.glob(".tempo/*/.task"):
        r = subprocess.run(state + ["show", os.path.dirname(p), "--json"], capture_output=True, text=True)
        if r.returncode == 0 and json.loads(r.stdout).get("fleet") == os.environ.get("TEMPO_FLEET"):
            return os.path.dirname(p)
if msg.startswith("/tempo:resume") and mine():
    st("pause", mine(), "--clear")
out({"type": "system", "subtype": "init", "session_id": "s"})
if kind == "limit":
    out({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": int(time.time()) + 1}})
    out({"type": "result", "is_error": True, "result": "usage limit", "num_turns": 1, "total_cost_usd": 0.1})
    sys.exit(1)
if kind == "error":
    out({"type": "result", "is_error": True, "subtype": "error_during_execution", "result": "boom", "num_turns": 2})
    sys.exit(1)
if kind == "waiting":
    td = claim()
    open(os.path.join(td, "esc-1.md"), "w").write("# Escalation\n")
    st("wait", td, "esc-1.md")
elif kind == "work":
    td = mine() or claim()
    for _ in range(300):
        if os.path.exists(os.path.join(d, "finish")):
            st("set", td, "--stage", "DONE")
            break
        if "PAUSE:" in st("log", td, "TRIAGE", "task.md", "PASS", "--next", "the next step"):
            st("pause", td)
            break
        time.sleep(0.1)
elif kind == "ci":
    td = claim()
    st("set", td, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
elif kind == "done":
    td = claim()
    st("set", td, "--pr", "https://github.com/o/r/pull/7")
    st("set", td, "--stage", "DONE")
elif kind == "resume-done":
    td = mine()
    status = json.loads(st("show", td, "--json"))["status"]
    if status == "WAITING-ON-JORGE":
        st("wait", td, "--clear")
    elif status in ("ABORTED", "FAILED"):  # resume 5.2
        st("set", td, "--status", "RUNNING")
    st("set", td, "--pr", "https://github.com/o/r/pull/7")
    st("set", td, "--stage", "DONE")
out({"type": "result", "is_error": False, "num_turns": 5, "total_cost_usd": 1.25,
     "permission_denials": [{"tool_name": "Bash"}]})
'''

GH = r'''#!PY
import json, os, sys, time
a = sys.argv[1:]
d = os.environ.get("FAKE")
if d:
    open(os.path.join(d, "gh-calls.txt"), "a").write(json.dumps(a) + "\n")
    f = os.path.join(d, "gh.json")
    if os.path.exists(f):  # {"down": bool, "sleep": s, "prs": {url: {"state": S, "checks": [bucket, ...] | null,
        #                                                          "checks_error": stderr, "view": {field: value}}}}
        s = json.load(open(f))
        time.sleep(s.get("sleep", 0))
        if s.get("down"):
            sys.stderr.write("error connecting to api.github.com\n"); sys.exit(1)
        pr = s.get("prs", {}).get(a[2], {})
        if a[:2] == ["pr", "view"]:  # "view": more fields of the PR, answered only when asked for, as gh does
            want = a[a.index("--json") + 1].split(",") if "--json" in a else []
            more = {k: v for k, v in pr.get("view", {}).items() if k in want}
            print(json.dumps({**more, "state": pr.get("state", "OPEN"), "url": a[2]})); sys.exit(0)
        if a[:2] == ["pr", "checks"]:
            if pr.get("checks_error"):  # gh's generic failure: exit 1, nothing on stdout
                sys.stderr.write(pr["checks_error"] + "\n"); sys.exit(1)
            if pr.get("checks") is None:
                sys.stderr.write("no checks reported on the 'x' branch\n"); sys.exit(1)
            print(json.dumps([{"bucket": x} for x in pr["checks"]]))  # with --json gh exits 0 whatever the checks say
            sys.exit(0)
if a[:2] == ["pr", "view"]:
    print(json.dumps({"state": "MERGED", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": "abc",
                      "url": "https://github.com/o/r/pull/7", "title": "t", "reviewDecision": "", "baseRefName": "main"}))
    sys.exit(0)
print("[]")
'''

NOTIFY = r'''#!PY
import json, os, sys
open(os.path.join(os.environ["FAKE"], "notify.txt"), "a").write(json.dumps(sys.argv[1:]) + "\n")
'''

# the desktop banner of a wait (the notifier's alert): the line that tells Jorge how to answer
ASKED = "/tempo:resume T-001 <answer>"

NO_WATCHER = ("NOTIFY: no fleet watcher runs: start it now with the Monitor tool (timeout_ms at its maximum; arm it "
              f"again when it expires or exits): {shlex.join([sys.executable, str(SCRIPTS / 'tempo_fleet.py'), 'status', '--watch'])}")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cls_tmp = Path(tempfile.mkdtemp(prefix="tempo-fleet-cls-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._cls_tmp, True)
        cls._git_tpl = cls._cls_tmp / "repo-tpl"
        cls._git_tpl.mkdir()
        subprocess.run(["git", "init", "-q", str(cls._git_tpl)], check=True)
        cls._bin = cls._cls_tmp / "bin"
        cls._bin.mkdir()
        for name, body in (("hc", HC), ("herdr-app", HERDR), ("tmux", TMUX), ("claude", CLAUDE), ("gh", GH),
                           ("osascript", NOTIFY), ("notify-send", NOTIFY)):
            p = cls._bin / name
            p.write_text(body.replace("#!PY", "#!" + PY, 1))
            p.chmod(0o755)
        # a guard behind the recording stubs: it records a banner call that got past them and never displays one
        cls._guard = cls._cls_tmp / "guard"
        cls._guard.mkdir()
        for name in ("osascript", "notify-send"):
            g = cls._guard / name
            g.write_text("#!" + PY + "\nimport json, os, sys\n"
                         f"open(os.environ['TEMPO_GUARD_LOG'], 'a').write(json.dumps([{name!r}] + sys.argv[1:]) + '\\n')\n")
            g.chmod(0o755)

    def setUp(self):
        if not hasattr(type(self), "_bin"):
            type(self).setUpClass()
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-fleet-test-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake = self.tmp / "fake"
        self.bin = self._bin
        self.fake.mkdir()
        self.repo = self.tmp / "repo"
        shutil.copytree(self._git_tpl, self.repo)
        # no folder holding a real hc or herdr-app is on the tests' PATH: no test can reach a real terminal or window
        real = [x for x in os.environ["PATH"].split(os.pathsep)
                if x and not any(os.path.exists(os.path.join(x, n)) for n in ("hc", "herdr-app"))]
        self.guard = self._guard
        path = os.pathsep.join([str(self.bin), str(self.guard), *real])
        for n in ("hc", "herdr-app"):
            self.assertEqual(shutil.which(n, path=path), str(self.bin / n))
        self.env = {**os.environ, "PATH": path, "FAKE": str(self.fake),
                    "TEMPO_GUARD_LOG": str(self.tmp / "guard.txt"),
                    "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "0", "TEMPO_NOTIFY": "0", "TEMPO_CLAIM": "0",
                    "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json"),
                    "TEMPO_NOTIFY_FILE": str(self.tmp / "notify.yaml"), "TEMPO_PUSHOVER_API": "http://127.0.0.1:9",
                    "TEMPO_SLACK_API": "http://127.0.0.1:9/api", "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "STATE_PY": str(SCRIPTS / "tempo_state.py"),
                    "TEMPO_FLEET_POLL": "0.2", "TEMPO_FLEET_LIMIT_MARGIN": "0", "TEMPO_FLEET_CI_MAX": "5",
                    "CLAUDE_CONFIG_DIR": str(self.tmp / "claude-home")}
        for k in ("TEMPO_FLEET", "TEMPO_FLEET_NOTIFY", "TEMPO_NOTIFY_SYNC", "TEMPO_NOTIFY_NOW",
                  "TEMPO_PUSHOVER_USER_KEY", "TEMPO_PUSHOVER_APP_TOKEN", "TEMPO_SLACK_WEBHOOK_URL",
                  "TEMPO_SLACK_BOT_TOKEN", "TEMPO_SLACK_CHANNEL"):
            self.env.pop(k, None)
        self.env.pop("HC_TERMINAL_ID", None)
        # the tests are no session of their own and run from their repo: `status` and the watcher show what that
        # repo started (#269)
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)
        self.env.pop("TEMPO_FLEET_SCOPE", None)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        # in this process too: the module functions read the registry and run the fakes
        for p in (mock.patch.dict(os.environ, self.env, clear=True),
                  mock.patch.object(tempo_procs, "HOME_CACHE", self.tmp / "cache")):
            p.start()
            self.addCleanup(p.stop)
        # after the patches, so it runs before they stop: while the registry is still this test's (#222)
        self.addCleanup(self.kill_supervisors)
        tempo_fleet.Headless.proc = None

    def notifier_on(self):
        """For a test that asserts what the notifier sent: every other test runs with TEMPO_NOTIFY=0. The notifier then
        runs inline in the supervisor or the test (a fake worker's `wait` starts none), and the stubs sit first on PATH."""
        self.env.pop("TEMPO_NOTIFY", None)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("TEMPO_NOTIFY", None)
        self.addCleanup(self.supervisors_end)

    def supervisors_end(self):
        """The supervisor tells after it writes a status (DONE): let each one finish its last banner while the stubs are
        still on PATH, before the cleanup that removes them. Only an ended worker's supervisor exits by itself; any
        other stays up for as long as its worker does, and the next cleanup kills it."""
        end = time.time() + 15
        while time.time() < end and any(r.get("supervisor_pid") and r.get("status") in tempo_fleet.ENDED
                                        and tempo_fleet.sup_alive(r) for r in tempo_fleet.records()):
            time.sleep(0.1)

    def kill_supervisors(self):
        """End this test's supervisors and workers, and only those. A record keeps the pid of a run that ended long
        ago; on a busy machine that pid soon names another process group (another test run's supervisor, or one of
        yours), so each pid is checked against its command line before its group is killed. It reads only this
        test's registry: run with the patches stopped, it would kill every live supervisor of the real one (#222)."""
        if not tempo_fleet.home().resolve().is_relative_to(self.tmp):
            return
        for r in tempo_fleet.records():
            mine = []
            if r.get("supervisor_pid") and tempo_fleet.sup_alive(r):
                mine.append(r["supervisor_pid"])
            if r.get("pid") and r.get("session_id") and tempo_fleet.Headless.ours(r):
                mine.append(r["pid"])
            for pid in mine:
                try:
                    os.killpg(int(pid), 9)
                except (OSError, ValueError):
                    pass

    def fleet(self, *args, code=0):
        r = _inproc.run_main(tempo_fleet.main, [*map(str, args)], env=self.env,
                             patches=((tempo_procs, "HOME_CACHE", Path(self.env["TEMPO_CACHE"])),))
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, code, out)
        return out

    def state(self, *args, fleet=None):
        env = {**self.env, "TEMPO_NOTIFY": "0"}  # the worker's `wait` starts no notifier of its own
        if fleet:
            env["TEMPO_FLEET"] = fleet
        buf_out, buf_err = io.StringIO(), io.StringIO()
        rc = 0
        old_cwd = os.getcwd()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(tempo_procs, "HOME_CACHE", Path(env["TEMPO_CACHE"])), \
                contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            try:
                os.chdir(self.repo)
                rc = tempo_state.main([*map(str, args)])
                rc = 0 if rc is None else int(rc)
            except SystemExit as ex:
                if ex.code is None or ex.code == 0:
                    rc = 0
                elif isinstance(ex.code, int):
                    rc = ex.code
                else:
                    buf_err.write(str(ex.code) + "\n")
                    rc = 1
            finally:
                os.chdir(old_cwd)
        self.assertEqual(rc, 0, buf_out.getvalue() + buf_err.getvalue())
        return buf_out.getvalue()

    def task(self, key, tid="T-001"):
        """Act as the worker's session: claim and init a task folder the way the orchestrator does."""
        d = self.repo / ".tempo" / tid
        self.state("init", d, "--task", tid, "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", fleet=key)
        return d

    def hc(self):
        return json.loads((self.fake / "hc.json").read_text())

    def herdr_up(self, **fields):
        put(self.fake / "herdr.json", json.dumps({"up": True, "spaces": {}, "closed": [], **fields}))

    def set_herdr(self, **fields):
        h = self.herdr()
        h.update(fields)
        put(self.fake / "herdr.json", json.dumps(h))

    def herdr(self):
        return json.loads((self.fake / "herdr.json").read_text())

    def set_hc(self, t, **fields):
        s = self.hc()
        s["terms"][t].update(fields)
        put(self.fake / "hc.json", json.dumps(s))

    def until(self, key, statuses, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            rec = tempo_fleet.load(key)
            if rec and rec["status"] in statuses:
                return rec
            time.sleep(0.1)
        self.fail(f"{key} never reached {statuses}: {tempo_fleet.load(key)}\n" +
                  (tempo_fleet.log_path(key).read_text() if tempo_fleet.log_path(key).exists() else ""))

    def eventually(self, check, timeout=15):
        """The supervisor writes the status first, then tells and tidies: wait for what comes after."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                if check():
                    return
            except OSError:
                pass
            time.sleep(0.1)
        self.assertTrue(check())

    def notes(self):
        p = self.fake / "notify.txt"
        return p.read_text() if p.exists() else ""

    def config(self, text):
        (self.repo / ".tempo").mkdir(exist_ok=True)
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\n" + text)

    def record(self, key="K-1", **fields):
        rec = {"key": key, "repo": str(self.repo), "cwd": str(self.repo), "request": "add a thing", "flow": "feature",
               "lane": None, "plan_only": False, "after": [], "stack_on": None, "backend": "hc",
               "fleet": {**tempo_fleet.DEFAULTS, "limit_wait_minutes": 0}, "cap": 3, "required_checks": [],
               "status": "RUNNING", "reason": None, "created": time.time() - 5, "runs": [], "session_id": "sid",
               "run_id": "run1"}
        rec.update(fields)
        tempo_fleet._save(rec)
        return rec

    def ledger_lines(self):
        """The ledger as its header and one tab-separated line per row."""
        names = tempo_fleet.LEDGER_HEAD.rstrip("\n").split("\t")
        return [tempo_fleet.LEDGER_HEAD.rstrip("\n")] + ["\t".join(row[n] for n in names)
                                                        for row in tempo_state.records("ledger").values()]

    def calls(self):
        p = self.fake / "claude-calls.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class CleanupKeepsTheRealRegistry(unittest.TestCase):
    """#222: Base's cleanup ends only its own test's supervisors. Its kill_supervisors once ran after the patches
    stopped, read the real registry and killed every live fleet supervisor on the machine."""

    def test_a_live_supervisor_in_the_outer_registry_survives_a_test(self):
        outer = Path(tempfile.mkdtemp(prefix="tempo-fleet-outer-")).resolve()
        self.addCleanup(shutil.rmtree, outer, True)
        sup = subprocess.Popen([PY, "-c", "import time; time.sleep(120)", "_supervise", "REAL-1"],
                               start_new_session=True)
        self.addCleanup(sup.wait)
        self.addCleanup(lambda: sup.poll() is None and sup.kill())
        state_seed.seed_record("fleet", "REAL-1", {"key": "REAL-1", "status": "RUNNING", "supervisor_pid": sup.pid},
                               cache=outer / "cache")
        with mock.patch.dict(os.environ, {"TEMPO_CACHE": str(outer / "cache")}), \
                mock.patch.object(tempo_procs, "HOME_CACHE", outer / "cache"):
            self.assertTrue(tempo_fleet.sup_alive(tempo_fleet.load("REAL-1")))

            class Inner(Base):
                def test_nothing(self):
                    pass

            result = unittest.TestResult()
            Inner("test_nothing").run(result)
            self.assertEqual(result.errors + result.failures, [])
            time.sleep(0.2)
            self.assertIsNone(sup.poll(), "a test's cleanup killed a supervisor of the outer (real) registry")


class Notify(Base):
    """What a fleet worker's changes send: a wait through the notifier's alert, every other status through its event."""
    def setUp(self):
        super().setUp()
        self.notifier_on()
        import notify_standin
        self.log = self.tmp / "req.jsonl"
        self.proc = subprocess.Popen([PY, str(Path(notify_standin.__file__)), "--port", "0", "--log", str(self.log)],
                                     stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._stop)
        line = self.proc.stdout.readline().strip()
        self.assertTrue(line.startswith("STANDIN READY "), line)
        base = f"http://127.0.0.1:{line.split()[-1]}"
        extra = {"TEMPO_PUSHOVER_API": base, "TEMPO_SLACK_API": base + "/api",
                 "TEMPO_PUSHOVER_USER_KEY": "u-key", "TEMPO_PUSHOVER_APP_TOKEN": "a-token"}
        self.env.update(extra)
        p = mock.patch.dict(os.environ, extra)
        p.start()
        self.addCleanup(p.stop)
        import tempo_notify
        for q in (mock.patch.dict(tempo_notify._SETTINGS, clear=True), mock.patch.dict(tempo_notify._REPOS, clear=True),
                  mock.patch.dict(tempo_notify._GOOD, clear=True)):
            q.start()
            self.addCleanup(q.stop)

    def _stop(self):
        self.proc.terminate()
        self.proc.wait(5)
        self.proc.stdout.close()

    def pushes(self):
        if not self.log.exists():
            return []
        rows = [json.loads(x) for x in self.log.read_text().splitlines() if x.strip()]
        return [r for r in rows if r["path"] == "/1/messages.json"]

    # ---- a question a watching session relays
    def held_worker(self, key="K-1", watched=True, question="esc-1.md", **fields):
        extra = {"TEMPO_NOTIFY_HOLD_POLL": "0.1"}
        self.env.update(extra)
        os.environ.update(extra)
        d = self.task(key)
        (d / question).write_text("# Escalation\n\n## 1 Question\nWhich?\n")
        self.state("wait", d, question)
        rec = self.record(key, task=d.name, task_dir=str(d), terminal="t1", status="WAITING", started_by="S1",
                          repo_id=str(self.repo / ".git"), **fields)
        if watched:
            self.watched()
        self.addCleanup(shutil.rmtree, self.repo / ".tempo", True)  # a hold timer exits once its task is gone
        return d, rec

    def watched(self):
        tempo_fleet.write_memory("fleet:aa.bb",
                                 {"pid": os.getpid(), "beat": time.time(), "session": "S1"})

    def terminal(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "down": False, "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 1, "screen": "> "}}}))

    def answered(self, d):
        import tempo_notify
        return tempo_notify.peek(d, tempo_state.read(d)).get("answered")

    def test_watched_question_sends_nothing(self):
        d, rec = self.held_worker()
        tempo_fleet.tell(rec, "WAITING", "the question")
        self.assertEqual((self.pushes(), self.notes()), ([], ""))

    def test_unwatched_question_alerts_at_once(self):
        d, rec = self.held_worker(watched=False)
        tempo_fleet.tell(rec, "WAITING", "the question")
        self.assertEqual(len(self.pushes()), 1)

    def test_stalled_alerts_with_a_live_watcher(self):
        d, rec = self.held_worker()
        tempo_fleet.tell(rec, "STALLED", "quiet for 45 min")
        self.assertEqual([r["form"]["message"] for r in self.pushes()], ["quiet for 45 min"])

    def test_session_pick_silences_the_wait(self):
        import tempo_notify
        d, rec = self.held_worker(watched=False)
        self.terminal()
        tempo_fleet.wake(rec, tempo_notify.SESSION_PICK + "a", by_you=True)
        self.assertEqual(self.answered(d), 1)
        tempo_notify.alert(d)
        with contextlib.redirect_stdout(io.StringIO()):
            tempo_notify.cmd_tick()
        self.assertEqual((self.pushes(), self.notes()), ([], ""))

    def test_the_send_is_recorded_before_the_receipt_is_cancelled(self):
        import tempo_notify
        d, rec = self.held_worker(watched=False)
        self.terminal()
        st = tempo_state.read(d)
        def emergency(L):
            L.at_seq(st, 1)
            L.data["receipt"] = {"id": "rcQA", "seq": 1, "expire": None}

        tempo_notify.update_ledger(d, emergency)  # an emergency was sent
        seen = []

        def cancel(notify, receipt):
            seen.append((receipt, tempo_fleet.load("K-1").get("wakes_due"), self.answered(d)))
            return {"ok": True, "final": True, "reason": ""}

        with mock.patch.object(tempo_notify.channels, "cancel_receipt", cancel):
            tempo_fleet.wake(rec, tempo_notify.SESSION_PICK + "a", by_you=True)
        self.assertEqual([x[0] for x in self.hc()["sent"]], ["t1"])  # the words went into the live session
        self.assertEqual(seen, [("rcQA", 1, 1)])

    def test_user_answer_marks_nothing(self):
        d, rec = self.held_worker(watched=False)
        self.terminal()
        tempo_fleet.wake(rec, "a, the short way", by_you=True)
        self.assertIsNone(self.answered(d))

    def test_pick_with_two_waiting_children_marks_nothing(self):
        import tempo_notify
        d, rec = self.held_worker(watched=False)
        self.terminal()
        self.state("wait", d, "--clear")
        kids = {}
        for name in ("T-002", "T-003"):
            c = self.task("K-1", name)
            (c / "esc-1.md").write_text("# Escalation\n")
            self.state("wait", c, "esc-1.md")
            kids[name] = {"folder": str(c)}
        st = tempo_state.read(d)
        st.update(flow="WORKSPACE", children=kids)
        state_seed.seed_task(d.parent, d.name, st)
        tempo_fleet.wake(rec, tempo_notify.SESSION_PICK + "a", by_you=True)
        for k in kids.values():
            self.assertIsNone(self.answered(Path(k["folder"])))

    def test_a_retry_note_undoes_an_earlier_pick(self):
        import tempo_notify
        d, rec = self.held_worker(watched=False)
        self.terminal()
        tempo_notify.answered(d, 1)
        tempo_fleet.wake(rec, "retry: The campaign was stopped and runs again.", by_you=True)
        self.assertIsNone(self.answered(d))

    def test_a_question_reported_again_alerts(self):
        import tempo_notify
        d, rec = self.held_worker(watched=False)
        tempo_notify.answered(d, 1)
        st = tempo_state.read(d)
        tempo_fleet.stop_for_jorge(rec, st, again=True)
        self.assertIsNone(self.answered(d))
        self.assertEqual(len(self.pushes()), 1)

    def test_parent_banner_is_skipped_while_children_are_held(self):
        d, rec = self.held_worker()
        self.state("wait", d, "--clear")
        c = self.task("K-1", "T-002")
        (c / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", c, "esc-1.md")
        st = tempo_state.read(d)
        st.update(flow="WORKSPACE", children={"a": {"folder": str(c)}})
        state_seed.seed_task(d.parent, d.name, st)
        tempo_fleet.tell(rec, "WAITING", "the child's question")
        self.assertEqual((self.pushes(), self.notes()), ([], ""))
        state_seed.drop_record("watcher", "fleet:aa.bb")
        tempo_fleet.tell(tempo_fleet.load("K-1"), "WAITING", "the child's question")
        self.assertIn("TEMPO fleet K-1", self.notes())

    def test_each_fleet_send_reads_the_settings_again(self):
        # the supervisor lives for hours: a failed read of the settings, or an old one, must not stay
        bad = self.tmp / "notify.yaml"  # the file TEMPO_NOTIFY_FILE names in Base
        bad.write_text("pushover: [unclosed\n")
        rec = self.record()
        rec = tempo_fleet.tell(rec, "STALLED", "first")
        self.assertEqual(self.pushes(), [])  # unreadable settings: the desktop only
        self.assertEqual(self.notes().count("TEMPO fleet K-1"), 1)
        bad.unlink()
        tempo_fleet.tell(rec, "BLOCKED", "second")
        self.assertEqual([r["form"]["message"] for r in self.pushes()], ["second"])

    def test_fleet_events_follow_remote_statuses(self):
        rec = self.record()
        for status, text in (("RUNNING", "run one"), ("CI-WAIT", "ci one"), ("DONE", "T-001 DONE: pr")):
            rec = tempo_fleet.tell(rec, status, text)
        self.assertEqual(self.pushes(), [])  # a status outside notify.fleet.remote_statuses stays on the desktop
        self.assertEqual(self.notes().count("TEMPO fleet K-1"), 3)
        for n, (status, text) in enumerate((("STALLED", "quiet for 45 min"), ("BLOCKED", "the base moved"),
                                            ("FAILED", "not started"))):
            rec = tempo_fleet.tell(rec, status, text)
            self.assertEqual(len(self.pushes()), n + 1, status)
            self.assertEqual(self.pushes()[-1]["form"]["title"], "TEMPO fleet K-1")
            self.assertEqual(self.pushes()[-1]["form"]["message"], text)
        self.assertEqual(self.notes().count("TEMPO fleet K-1"), 6)
        # the same status and text again is not told again
        tempo_fleet.tell(tempo_fleet.load("K-1"), "FAILED", "not started")
        self.assertEqual(len(self.pushes()), 3)
        # the screen-line WAITING (no task state) is an event: the desktop, not Pushover
        rec = self.record("K-2")
        tempo_fleet.tell(rec, "WAITING", "TEMPO WAITING: X-1 BUILD /x/esc-1.md")
        self.assertEqual(len(self.pushes()), 3)
        self.assertIn("TEMPO WAITING: X-1", self.notes())

    def test_a_wait_is_one_message_not_two(self):
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n\n## 1. Question\n\nWhich?\n")
        env = {**self.env, "TEMPO_NOTIFY_SYNC": "1"}  # the worker's own `wait` sends the alert inline
        r = subprocess.run([PY, str(SCRIPTS / "tempo_state.py"), "wait", str(d), "esc-1.md"], capture_output=True,
                           text=True, env=env, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.pushes()), 1)
        rec = self.record(task="T-001", task_dir=str(d))
        tempo_fleet.stop_for_jorge(rec, tempo_fleet.task_state(rec))
        self.assertEqual(len(self.pushes()), 1)  # the supervisor's alert finds the wait in the ledger

    def test_the_supervisor_sends_a_wait_the_worker_did_not(self):
        d = self.waiting(self.task("K-1"))
        rec = self.record(task="T-001", task_dir=str(d))
        tempo_fleet.stop_for_jorge(rec, tempo_fleet.task_state(rec))
        self.assertEqual(len(self.pushes()), 1)
        self.assertTrue(self.pushes()[0]["form"]["title"].startswith("TEMPO T-001"))

    def waiting(self, d):
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        return d

    def test_fleet_notify_false_silences_the_supervisor(self):
        d = self.waiting(self.task("K-1"))
        rec = self.record(task="T-001", task_dir=str(d), fleet={**tempo_fleet.DEFAULTS, "limit_wait_minutes": 0,
                                                                "notify": False})
        tempo_fleet.stop_for_jorge(rec, tempo_fleet.task_state(rec))
        for status in ("STALLED", "BLOCKED", "FAILED", "DONE"):
            rec = tempo_fleet.tell(rec, status, f"{status} text")
        self.assertEqual((self.pushes(), self.notes()), ([], ""))
        # TEMPO_FLEET_NOTIFY=0 does the same for a worker whose fleet.notify is on
        rec = self.record("K-2", task="T-001", task_dir=str(d))
        with mock.patch.dict(os.environ, {"TEMPO_FLEET_NOTIFY": "0"}):
            tempo_fleet.stop_for_jorge(rec, tempo_fleet.task_state(rec))
            tempo_fleet.tell(rec, "STALLED", "quiet")
        self.assertEqual((self.pushes(), self.notes()), ([], ""))


class Backend(Base):
    def test_auto_prefers_hc_then_tmux_then_headless(self):
        self.assertEqual(tempo_fleet.choose_backend("auto")[0], "hc")
        put(self.fake / "hc.json", json.dumps({"next": 1, "terms": {}, "sent": [], "down": True}))
        self.assertEqual(tempo_fleet.choose_backend("auto")[0], "tmux")
        put(self.fake / "tmux.json", json.dumps({"sessions": {}, "sent": [], "absent": True}))
        name, why = tempo_fleet.choose_backend("auto")
        self.assertEqual(name, "headless")
        self.assertIn("hc server status failed", why)
        with self.assertRaises(RuntimeError):
            tempo_fleet.choose_backend("tmux")  # forced, and not there: refused, never another one silently
        self.assertIn("BACKEND: headless", self.fleet("backend"))

    def test_the_worker_command_line_pins_lane_settings_and_isolates_the_session(self):
        home = self.tmp / "claude-home"
        home.mkdir()
        (home / "settings.json").write_text(json.dumps({"enabledPlugins": {
            "tempo@claude-skills": True, "roast@x": True, "atlassian-multi@claude-skills": True, "off@x": False}}))
        rec = self.record(lane="S", fleet={**tempo_fleet.DEFAULTS, "models": {"S": "sonnet"}, "effort": {"S": "medium"},
                                           "keep_plugins": ["atlassian-multi"], "max_usd": 5})
        argv = tempo_fleet.worker_argv(rec, "/tempo:feature --auto x", headless=False)
        self.assertEqual(argv[:2], ["claude", "/tempo:feature --auto x"])  # the message before any variadic flag
        for pair in (["--model", "sonnet"], ["--effort", "medium"], ["--permission-mode", "bypassPermissions"],
                     ["--session-id", "sid"], ["--disallowedTools", "ScheduleWakeup,CronCreate,AskUserQuestion"]):
            self.assertIn(pair, [argv[i:i + 2] for i in range(len(argv))])
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(settings["enabledPlugins"], {"roast@x": False})  # tempo and the kept plugin stay on
        self.assertEqual(settings["outputStyle"], "default")
        # its status line keeps the account's usage readings for a campaign
        self.assertEqual(settings["statusLine"]["type"], "command")
        self.assertTrue(settings["statusLine"]["command"].endswith("tempo_usage.py record"))
        self.assertNotIn("--max-budget-usd", argv)  # interactive sessions take no budget
        headless = tempo_fleet.worker_argv(rec, "m", headless=True)
        self.assertEqual(headless[:3], ["claude", "-p", "m"])
        self.assertIn("stream-json", headless)
        self.assertEqual(headless[headless.index("--max-budget-usd") + 1], "5")
        env = tempo_fleet.worker_env(rec, headless=True)
        self.assertEqual((env["TEMPO_FLEET"], env["TEMPO_FLEET_CI"], env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"],
                          env["ENABLE_CLAUDEAI_MCP_SERVERS"], env["CLAUDE_CODE_DISABLE_ADVISOR_TOOL"]),
                         ("K-1", "detach", "0", "false", "1"))
        self.assertNotIn("TEMPO_FLEET_CI", tempo_fleet.worker_env(rec, headless=False))  # a live session watches CI itself
        # an hc or tmux worker gets no os.environ: its status line must write the usage reading to the fleet's cache,
        # never to ~/.cache/tempo, so a campaign under TEMPO_CACHE reads it
        live = tempo_fleet.worker_env(rec, headless=False)
        self.assertEqual((live["TEMPO_CACHE"], live["CLAUDE_CONFIG_DIR"]),
                         (str(self.tmp / "cache"), str(self.tmp / "claude-home")))
        with mock.patch.dict(os.environ, {"TEMPO_CACHE": ""}):
            self.assertNotIn("TEMPO_CACHE", tempo_fleet.worker_env(rec, headless=False))
        plain = self.record(key="K-2", lane="M")  # a lane with no pin passes no --model or --effort
        self.assertNotIn("--model", tempo_fleet.worker_argv(plain, "m", False))
        self.assertNotIn("--effort", tempo_fleet.worker_argv(plain, "m", False))

    def test_a_fleet_worker_cannot_open_the_question_dialog(self):
        # #226, #233: a worker that asks with AskUserQuestion blocks on a dialog, and `answer` refuses it. Every
        # worker the fleet starts, a fresh one or a resumed one, runs without the tool, so it stops only at the wait.
        rec = self.record(lane="M")
        for message in ("/tempo:feature --auto x", "/tempo:resume K-1 The campaign retries this task"):
            for headless in (False, True):
                argv = tempo_fleet.worker_argv(rec, message, headless)
                self.assertIn("--disallowedTools", argv)
                blocked = argv[argv.index("--disallowedTools") + 1].split(",")
                self.assertIn("AskUserQuestion", blocked, f"{message!r} headless={headless}: {argv}")
                self.assertTrue({"ScheduleWakeup", "CronCreate"} <= set(blocked))

    def test_the_escalation_step_and_the_resume_reshow_exclude_fleet_workers_from_the_dialog(self):
        # #226, #233: the orchestrator's dialog step (4.2 step 3.1) and resume's re-show of an open escalation
        # (commands/resume.md step 5) must say a fleet worker never opens the dialog.
        skill = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text()
        step = next(x for x in skill.splitlines() if x.startswith("3.1 IF the AskUserQuestion tool is available"))
        self.assertIn("fleet", step.lower(), step)
        resume = (PLUGIN / "commands" / "resume.md").read_text()
        reshow = next(x for x in resume.splitlines() if "show me the open escalation's question" in x)
        self.assertIn("fleet", reshow.lower(), reshow)

    def test_a_fleet_worker_text_never_opens_the_dialog(self):
        skill = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text()
        step = next(x for x in skill.splitlines() if x.startswith("3.1 IF the AskUserQuestion tool is available"))
        self.assertIn("TEMPO_FLEET", step)
        self.assertIn("never opens the dialog", step)
        resume = (PLUGIN / "commands" / "resume.md").read_text()
        reshow = next(x for x in resume.splitlines() if "show me the open escalation's question" in x)
        self.assertIn("TEMPO_FLEET", reshow)

    def test_resume_reshow_names_the_dialog_for_a_non_fleet_session(self):
        resume = (PLUGIN / "commands" / "resume.md").read_text()
        reshow = next(x for x in resume.splitlines() if "as orchestrator 4.2 step 3 says" in x)
        for word in ("step 3.1", "AskUserQuestion", "(Recommended)", "printenv TEMPO_FLEET", "$TEMPO_FLEET"):
            self.assertIn(word, reshow)
        self.assertTrue("GATE-EXPLAIN" in reshow or "Explain: PENDING" in reshow)

    def test_resume_reshow_states_the_order_message_then_dialog_then_end(self):
        resume = (PLUGIN / "commands" / "resume.md").read_text()
        reshow = next(x for x in resume.splitlines() if "as orchestrator 4.2 step 3 says" in x)
        one, two, three = reshow.find("(1)"), reshow.find("(2)"), reshow.find("(3)")
        self.assertTrue(0 <= one < two < three)
        self.assertTrue(0 <= reshow.find("own text reply") < two)
        self.assertTrue(0 <= reshow.find("TEMPO WAITING:") < two)
        self.assertIn("AskUserQuestion", reshow[two:])
        self.assertIn("end the turn", reshow[three:])
        self.assertIn("same turn", reshow)
        skill = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text()
        step = next(x for x in skill.splitlines() if x.startswith("3.1 IF the AskUserQuestion tool is available"))
        for word in ("after the message", "same turn", "end the turn"):
            self.assertIn(word, step)

    def test_the_dialog_question_itself_holds_the_waiting_line_and_the_recommendation(self):
        # #249: the model does not reliably write the message as its own text, and a dialog covers it anyway
        resume = (PLUGIN / "commands" / "resume.md").read_text()
        reshow = next(x for x in resume.splitlines() if "as orchestrator 4.2 step 3 says" in x)
        skill = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text()
        step = next(x for x in skill.splitlines() if x.startswith("3.1 IF the AskUserQuestion tool is available"))
        for text in (reshow[reshow.find("(2)"):], step[step.find("question text"):]):
            self.assertIn("question text", text)
            self.assertIn("TEMPO WAITING:", text)
            self.assertIn("Recommendation: (<letter>)", text)

    def test_resume_reads_marked_words_as_the_answer(self):  # #247
        resume = (PLUGIN / "commands" / "resume.md").read_text().splitlines()
        step = next((x for x in resume if x.startswith("2.4 ")), "")
        self.assertIn("`answer:`", step)
        for skipped in ("2.0.1", "2.3", "4.2.0"):
            self.assertIn(skipped, step)

    def test_resume_reads_a_retry_note_as_no_answer(self):
        # #245: the campaign's retry words open with `retry:`, a note and never the answer to an open question
        resume = (PLUGIN / "commands" / "resume.md").read_text().splitlines()
        step = next((x for x in resume if x.startswith("2.3 ")), "")
        self.assertIn("retry:", step)
        costly = next(x for x in resume if "no answer is given and the open stop is a COSTLY stop" in x)
        self.assertIn("retry:", costly)
        stuck = next(x for x in resume if "the open escalation is a CI-STUCK" in x)
        self.assertIn("retry:", stuck)

    def test_a_worker_keeps_the_users_status_line_and_still_records_usage(self):
        import tempo_usage
        home = self.tmp / "claude-home"
        home.mkdir()
        # the user's own status line: it reads the same stdin Claude Code sends and prints from it
        mine = home / "my-statusline.py"
        mine.write_text("import json, sys\nd = json.load(sys.stdin)\n"
                        "print('MINE ' + d['model']['display_name'] + ' in ' + d['workspace']['current_dir'])\n")
        user_cmd = shlex.join([PY, str(mine)])
        (home / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": user_cmd}}))
        rec = self.record(lane="S")
        argv = tempo_fleet.worker_argv(rec, "m", headless=False)
        settings = json.loads(argv[argv.index("--settings") + 1])
        status = {"model": {"display_name": "Opus"}, "workspace": {"current_dir": "/w/repo"},
                  "rate_limits": {"five_hour": {"used_percentage": 42, "resets_at": 1900000000},
                                  "seven_day": {"used_percentage": 59, "resets_at": 1900500000}}}
        given = json.dumps(status)
        want = subprocess.run(user_cmd, shell=True, input=given, capture_output=True, text=True, env=self.env).stdout
        self.assertEqual(want, "MINE Opus in /w/repo\n")
        # Claude Code runs the worker's status line through a shell, the status JSON on stdin
        r = subprocess.run(settings["statusLine"]["command"], shell=True, input=given, capture_output=True, text=True,
                           env={**self.env, "TEMPO_FLEET": "K-1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, want, "the worker's status line must print the user's own status line unchanged")
        got = tempo_usage.readings()  # and TEMPO still keeps the account's usage reading
        self.assertEqual((got["five_hour"]["used_pct"], got["seven_day"]["used_pct"]), (42.0, 59.0))

    def test_first_message_always_runs_on_autopilot_and_names_its_dependency(self):
        self.record(key="A-1", task="A-1", task_dir=str(self.repo / ".tempo" / "A-1"))
        rec = self.record(key="B-2", lane="M", after=["A-1"], stack_on="A-1", request="add b")
        msg = tempo_fleet.first_message(rec)
        self.assertTrue(msg.startswith("/tempo:feature --auto --no-explain --lane M add b Fleet note: It builds on fleet "
                                       "task A-1"), msg)
        self.assertEqual(tempo_fleet.first_message(self.record(key="P", flow="plan", lane="L")),
                         "/tempo:plan --auto --no-explain add a thing")
        self.assertEqual(tempo_fleet.first_message(self.record(key="R", task="T-009")), "/tempo:resume T-009")


class Start(Base):
    def test_start_refuses_explain_unknown_dependencies_and_a_running_task(self):
        self.assertIn("--explain", self.fleet("start", "K-1", "--repo", self.repo, "--", "--explain", "add x", code=1))
        self.assertIn("always runs --auto", self.fleet("start", "K-1", "--repo", self.repo, "--", "--no-auto x", code=1))
        self.assertIn("--onto adjusts an existing task", self.fleet("start", "K-1", "--repo", self.repo, "--", "--onto T-7 rename it", code=1))
        self.assertIn("no such fleet worker", self.fleet("start", "K-1", "--repo", self.repo, "--after", "Z-9", "--", "x", code=1))
        self.assertIn("neither a git repo nor a TEMPO workspace root", self.fleet("start", "K-1", "--repo", self.tmp, "--", "x", code=1))
        self.task("OTHER", tid="K-1")
        self.assertIn("resume it with /tempo:resume K-1", self.fleet("start", "K-1", "--repo", self.repo, "--", "x", code=1))
        self.assertEqual(tempo_fleet.records(), [])

    def test_a_new_worker_does_not_inherit_an_earlier_workers_cost(self):
        import tempo_usage
        state_seed.seed_record("usd", "AV-101", {"sessions": {"s-old": 4.0}})
        self.assertEqual(tempo_usage.worker_usd("AV-101"), 4.0)
        self.assertIn("no such fleet worker", self.fleet("start", "AV-101", "--repo", self.repo, "--after", "Z-9",
                                                        "--", "x", code=1))
        self.assertEqual(tempo_usage.worker_usd("AV-101"), 4.0)  # a refused start keeps it
        self.assertIn("AV-101  RUNNING", self.fleet("start", "AV-101", "--repo", self.repo, "--", "add x"))
        self.assertIsNone(tempo_usage.worker_usd("AV-101"))

    def test_hc_worker_is_labelled_and_gets_the_tempo_command_as_its_first_message(self):
        out = self.fleet("start", "PD-1", "--repo", self.repo, "--lane", "S", "--", "--auto", "add a button")
        self.assertIn("PD-1  RUNNING", out)
        self.assertIn("hc attach t1", out)  # the Herdr window is closed: a background terminal, and where to see it
        (t,) = self.hc()["terms"].values()
        self.assertEqual(t["labels"]["tempo-fleet"], "PD-1")
        self.assertEqual(t["labels"]["tempo-fleet-run"], tempo_fleet.load("PD-1")["run_id"])
        self.assertTrue({"--no-parent", "--outlive-parent", "--bg"} <= set(t["opts"]))
        self.assertEqual(t["cwd"], str(self.repo))
        self.assertEqual(t["argv"][:2], ["env", "TEMPO_FLEET=PD-1"])
        self.assertIn("/tempo:feature --auto --no-explain --lane S add a button", t["argv"])  # once each, as the fleet adds them
        rec = tempo_fleet.load("PD-1")
        self.assertEqual((rec["backend"], rec["terminal"], rec["cap"]), ("hc", "t1", 3))
        self.assertIn("PD-1 is already in the fleet", self.fleet("start", "PD-1", "--repo", self.repo, "--", "x", code=1))

    def test_config_explain_never_stops_a_worker_so_every_worker_gets_no_explain(self):
        # task.explain: true in config turns GATE-EXPLAIN on for every task, on autopilot too (orchestrator 1.0.4);
        # --no-explain in the request overrides it, so a fleet worker never stops to explain (#178)
        self.config("task:\n  explain: true\n")
        self.fleet("start", "EX-1", "--repo", self.repo, "--", "add a thing --no-explain")
        (t,) = self.hc()["terms"].values()
        msg = [x for x in t["argv"] if x.startswith("/tempo:")][0]
        self.assertTrue(msg.startswith("/tempo:feature --auto --no-explain "), msg)
        self.assertEqual(msg.split().count("--no-explain"), 1, msg)  # the user's own flag is not doubled
        for flow in ("bug", "plan"):
            self.assertIn("--no-explain", tempo_fleet.first_message(self.record(key="F-" + flow, flow=flow)))

    def test_a_workspace_root_is_accepted_and_its_workers_run_there(self):
        # a TEMPO workspace root is no git repo (orchestrator 1.1.2); its workers run workspace tasks in it
        ws = self.tmp / "ws"
        (ws / ".tempo").mkdir(parents=True)
        (ws / ".tempo" / "workspace.yaml").write_text("version: 1\nworkspace: {name: w}\nrepos:\n  repo: {path: ../repo}\n")
        out = self.fleet("start", "WS-1", "--repo", ws, "--", "add a thing in both repos")
        self.assertIn("WS-1  RUNNING", out)
        (t,) = self.hc()["terms"].values()
        self.assertEqual(t["cwd"], str(ws))
        rec = tempo_fleet.load("WS-1")
        self.assertEqual((rec["repo"], rec["cwd"]), (str(ws), str(ws)))


class Herdr(Base):
    """#179: with the Herdr window open, each hc worker is a space named `tempo: <KEY>`, labelled like a background
    terminal, so status, answer, the notifiers and stop work the same."""

    def test_a_worker_opens_a_herdr_space_named_after_its_key_and_is_labelled(self):
        self.herdr_up()
        out = self.fleet("start", "PD-9", "--repo", self.repo, "--lane", "S", "--", "add a button")
        self.assertIn("PD-9  RUNNING", out)
        self.assertIn('Herdr space "tempo: PD-9"', out)
        (sp,) = self.herdr()["spaces"].values()
        args = sp["args"]
        self.assertEqual((args["name"], args["folder"], args["focus"]), ("tempo: PD-9", str(self.repo), False))
        self.assertNotIn("task", args)  # a first message given as `task` is shown and never run
        self.assertEqual(args["argv"][:2], ["env", "TEMPO_FLEET=PD-9"])
        self.assertIn("/tempo:feature --auto --no-explain --lane S add a button", args["argv"])
        rec = tempo_fleet.load("PD-9")
        t = self.hc()["terms"][rec["terminal"]]
        self.assertEqual(t["labels"], {"tempo-fleet": "PD-9", "tempo-fleet-run": rec["run_id"]})
        self.assertEqual((rec["backend"], rec["space"]), ("hc", "sp1"))
        self.assertNotIn("run", [json.loads(x)[0] for x in (self.fake / "hc-calls.txt").read_text().splitlines()])
        self.assertIn('Herdr space "tempo: PD-9"', self.fleet("status", "PD-9"))
        # answered and stopped through the labels, like a background terminal; stop closes its space
        d = self.task("PD-9")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.set_hc(rec["terminal"], status="done")
        self.until("PD-9", {"WAITING"})
        self.fleet("answer", "PD-9", "--", "take option a")
        self.assertEqual(self.hc()["sent"], [[rec["terminal"], "/tempo:resume T-001 take option a"]])
        self.fleet("stop", "PD-9")
        self.assertNotIn(rec["terminal"], self.hc()["terms"])
        self.assertEqual(self.herdr()["closed"], ["sp1"])

    def test_a_space_whose_terminal_cannot_be_labelled_is_closed_and_a_background_terminal_used(self):
        self.herdr_up()
        s = json.loads((self.fake / "hc.json").read_text()) if (self.fake / "hc.json").exists() else \
            {"next": 1, "terms": {}, "sent": []}
        s["label_fails"] = True
        put(self.fake / "hc.json", json.dumps(s))
        out = self.fleet("start", "PD-8", "--repo", self.repo, "--", "add a thing")
        self.assertIn("PD-8  RUNNING", out)
        self.assertEqual(self.herdr()["closed"], ["sp1"])  # never a worker the fleet cannot recognise
        rec = tempo_fleet.load("PD-8")
        self.assertIsNone(rec.get("space"))
        t = self.hc()["terms"][rec["terminal"]]
        self.assertIn("--bg", t["opts"])
        # the space's claude already started with its session id: the fallback gets a new one, and the record keeps it
        space_sid = (a := self.herdr()["spaces"]["sp1"]["args"]["argv"])[a.index("--session-id") + 1]
        sid = t["argv"][t["argv"].index("--session-id") + 1]
        self.assertNotEqual(sid, space_sid)
        self.assertEqual((rec["session_id"], rec["runs"][-1]["session_id"]), (sid, sid))
        self.assertEqual(t["labels"]["tempo-fleet"], "PD-8")
        self.assertIn(f"hc attach {rec['terminal']}", out)


    def test_ending_a_worker_whose_space_holds_another_tab_leaves_the_space_open(self):
        self.herdr_up()
        self.fleet("start", "PD-7", "--repo", self.repo, "--", "add a thing")
        h = self.herdr()
        h["spaces"]["sp1"]["extra"] = ["t9"]  # a shell the user opened beside the worker
        put(self.fake / "herdr.json", json.dumps(h))
        t = tempo_fleet.load("PD-7")["terminal"]
        self.fleet("stop", "PD-7")
        self.assertNotIn(t, self.hc()["terms"])  # the worker's terminal ends
        self.assertEqual(self.herdr()["closed"], [])  # the space and the user's tab stay

    def test_a_worker_whose_terminal_is_gone_still_has_its_space_closed(self):
        self.herdr_up()
        self.fleet("start", "PD-6", "--repo", self.repo, "--", "add a thing")
        self.until("PD-6", {"RUNNING"})  # start waits 5 s for the launch: a slow machine records it later
        s = self.hc()
        s["terms"].clear()
        put(self.fake / "hc.json", json.dumps(s))
        self.fleet("stop", "PD-6")
        self.assertEqual(self.herdr()["closed"], ["sp1"])  # else a relaunch would open a second space of that name

    def test_stop_after_the_fleet_saw_the_terminal_gone_still_closes_its_space(self):
        self.herdr_up()
        self.fleet("start", "PD-7", "--repo", self.repo, "--", "add a thing")
        self.until("PD-7", {"RUNNING"})
        s = self.hc()
        s["terms"].clear()
        put(self.fake / "hc.json", json.dumps(s))
        self.until("PD-7", {"FAILED"})  # the supervisor looks first: no task folder was made, so the worker has failed
        self.assertIn("closed its space", self.fleet("stop", "PD-7"))
        self.assertEqual(self.herdr()["closed"], ["sp1"])

    def test_a_space_new_that_fails_after_making_the_space_closes_only_that_new_space(self):
        # a space of the same name the user already had is older: it stays
        self.herdr_up(new_fails=True, spaces={"sp0": {"name": "tempo: PD-5", "terminal": "t99", "args": {}}})
        out = self.fleet("start", "PD-5", "--repo", self.repo, "--", "add a thing")
        self.assertIn("PD-5  RUNNING", out)
        self.assertEqual(self.herdr()["closed"], ["sp2"])
        rec = tempo_fleet.load("PD-5")
        self.assertIn("--bg", self.hc()["terms"][rec["terminal"]]["opts"])  # the background terminal instead

    def test_a_space_new_that_fails_when_the_spaces_cannot_be_listed_again_starts_nothing_more(self):
        self.herdr_up(new_fails=True, ls_down_after_new=True)
        self.fleet("start", "PD-4", "--repo", self.repo, "--", "add a thing")
        self.eventually(lambda: (tempo_fleet.load("PD-4").get("launching") or {}).get("failed"), timeout=30)
        mark = tempo_fleet.load("PD-4")["launching"]  # a space may run: it is looked for until the mark is old
        tempo_fleet.update("PD-4", launching={**mark, "at": time.time() - 400})
        rec = self.until("PD-4", {"STALLED"})
        self.assertIn("could not list the Herdr spaces", rec["reason"])
        calls = [json.loads(x)[0] for x in (self.fake / "hc-calls.txt").read_text().splitlines()]
        self.assertNotIn("run", calls)  # never a second copy next to one that may run unlabelled

    def test_a_relaunch_that_stalls_forgets_the_space_it_closed(self):
        self.herdr_up(spaces={"sp1": {"name": "K-1", "terminal": "t1", "args": {}}}, new_fails=True, ls_down_after_new=True)
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "name": None, "cwd": str(self.repo), "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"},
            "argv": [], "opts": [], "state": "exited", "status": "done", "turn": 1, "screen": ""}}}))
        tempo_fleet.launch(self.record(terminal="t1", space="sp1", status="RELAUNCH"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["launching"]["step"]), ("STARTING", "run"))  # a space of it may run
        self.assertIn("sp1", self.herdr()["closed"])
        self.assertIsNone(rec.get("space"))  # status never points at a space that is gone


class FakeBackend:
    """A backend that opens nothing: it keeps what was launched, typed and ended, and answers a look as told."""
    launched, sent, ended, found, fail, after = [], [], [], ("none", None), None, staticmethod(lambda: None)

    @classmethod
    def reset(cls):
        cls.launched, cls.sent, cls.ended, cls.found, cls.fail = [], [], [], ("none", None), None
        cls.after = staticmethod(lambda: None)

    def launch(self, rec, argv, env):
        type(self).launched.append(rec["run_id"])
        self.after()
        if self.fail:
            raise RuntimeError(self.fail)
        return {"terminal": "t9", "name": "n"}

    def look(self, rec):
        return self.found

    def look_command(self, rec):
        return "look-it-up"

    def probe(self, rec):
        return {"alive": True, "status": "working"}

    def info(self, rec, strict=False):
        return {"state": "live"}

    def read(self, rec, lines=40, strict=False):
        return ""

    def send(self, rec, text):
        type(self).sent.append(text)
        self.after()

    def end(self, rec):
        type(self).ended.append(rec.get("terminal"))

    def attach(self, rec):
        return "attach"


class Faked(Base):
    def setUp(self):
        super().setUp()
        FakeBackend.reset()
        self.refused = 0
        real = tempo_state.change_record

        def change(kind, key, fn, **more):
            if self.refused and kind == "fleet":
                self.refused -= 1
                raise tempo_state.StoreError("REFUSED: the TEMPO database is busy")
            return real(kind, key, fn, **more)

        for p in (mock.patch.dict(tempo_fleet.IMPLS, {"hc": FakeBackend}),
                  mock.patch.object(tempo_state, "change_record", change),
                  mock.patch.object(tempo_fleet, "SUPERVISING", False)):
            p.start()
            self.addCleanup(p.stop)

    def refuse(self, times=10 ** 6):
        self.refused = times

    def mark(self, age=0, step="run"):
        return {"at": time.time() - age, "step": step, "back": "QUEUED", "supervisor": 1}


class Recovery(Faked):
    """What is left after a supervisor or a command that did not finish."""

    def look_at(self, key="K-1"):
        got = tempo_fleet.tick(tempo_fleet.load(key))
        return got, tempo_fleet.load(key)

    def idle(self):
        return mock.patch.object(FakeBackend, "probe", lambda self, rec: {"alive": True, "status": "idle"})

    def test_an_old_mark_is_judged_before_any_status_and_nothing_is_typed_again(self):
        for status in ("LIMIT", "BLOCKED"):
            with self.subTest(status):
                FakeBackend.reset()
                self.record(terminal="t1", status=status, sending=time.time() - 400, sending_words="take a",
                            limit_wake=True, limit_until=time.time() - 1, answer="take a")
                with self.idle():
                    for _ in range(3):
                        _, rec = self.look_at()
                self.assertEqual((rec["status"], rec["sending"], rec["limit_wake"], FakeBackend.sent),
                                 ("STALLED", None, None, []))
                self.assertIn("words may have been typed", rec["reason"])
                self.assertIn("take a", rec["reason"])  # for a person to send again

    def test_that_stall_holds_until_the_session_works_asks_or_gets_words(self):
        self.record(terminal="t1", sending=time.time() - 400)
        with self.idle():
            self.look_at()
            _, rec = self.look_at()
        self.assertEqual(rec["status"], "STALLED")
        _, rec = self.look_at()  # the fake's session works
        self.assertEqual((rec["status"], rec["typed_unsure"]), ("RUNNING", None))

    def test_a_judged_session_with_an_open_question_waits_on_you(self):
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.record(terminal="t1", sending=time.time() - 400)
        with self.idle():
            _, rec = self.look_at()
        self.assertEqual((rec["status"], rec["sending"]), ("WAITING", None))

    def test_a_dead_session_loses_its_mark(self):
        self.record(terminal="t1", sending=time.time() - 400)
        with mock.patch.object(FakeBackend, "probe", lambda self, rec: {"alive": False}):
            _, rec = self.look_at()
        self.assertIsNone(rec["sending"])

    def test_every_end_takes_the_marks_off_and_keeps_the_note(self):
        for status in sorted(tempo_fleet.ENDED):
            with self.subTest(status):
                self.record(launching=self.mark(), sending=time.time(), closing=time.time(), reason="why")
                rec = tempo_fleet.update("K-1", status=status)
                self.assertEqual((rec["launching"], rec["sending"], rec["closing"]), (None, None, None))
                self.assertTrue(rec["reason"].startswith("why; a session started at "), rec["reason"])
                self.assertIn("may still run", rec["reason"])
        other = self.record(key="B", status="QUEUED", cap=1)
        self.assertIsNone(tempo_fleet.slot_wait(other))

    def drop(self, found):
        d = self.task("K-1")
        self.record(status="STALLED", launching=self.mark(), terminal=None, task_dir=str(d), task="T-001")
        self.state("drop", d, "--why", "x")
        FakeBackend.found = found
        return tempo_fleet.settle_dropped(tempo_fleet.load("K-1"))

    def test_a_dropped_task_ends_the_session_of_an_unrecorded_run(self):
        rec = self.drop(("found", {"terminal": "t5", "name": "n"}))
        self.assertEqual((rec["status"], rec["launching"], "may still run" in rec["reason"]), ("ABORTED", None, False))
        self.assertIn("t5", FakeBackend.ended)

    def test_a_dropped_task_whose_session_cannot_be_told_says_it_may_run(self):
        rec = self.drop(("unknown", "no answer"))
        self.assertIn("may still run", rec["reason"])

    def test_not_known_is_looked_for_until_the_mark_is_old(self):
        self.record(status="STARTING", launching=self.mark(age=5), terminal=None)
        FakeBackend.found = ("unknown", "no answer")
        got, rec = self.look_at()
        self.assertEqual((got is not None, rec["status"], FakeBackend.launched), (True, "STARTING", []))
        tempo_fleet.update("K-1", launching=self.mark(age=400))
        got, rec = self.look_at()
        self.assertEqual((got, rec["status"], FakeBackend.launched), (None, "STALLED", []))

    def test_an_error_that_may_be_a_time_out_keeps_the_mark_and_looks_again(self):
        FakeBackend.fail = "timed out"
        rec = tempo_fleet.launch(self.record(status="RELAUNCH"), "go")
        self.assertEqual((rec["status"], rec["launching"]["step"]), ("STARTING", "run"))
        FakeBackend.found = ("found", {"terminal": "t5", "name": "n"})  # it opened late
        _, rec = self.look_at()
        self.assertEqual((rec["status"], rec["terminal"], len(FakeBackend.launched)), ("RUNNING", "t5", 1))

    def test_an_error_with_no_session_after_300_s_stalls_and_launches_no_second_time(self):
        FakeBackend.fail = "timed out"
        rec = tempo_fleet.launch(self.record(status="RELAUNCH"), "go")
        tempo_fleet.update("K-1", launching={**rec["launching"], "at": time.time() - 400})
        _, rec = self.look_at()
        self.assertEqual((rec["status"], rec["launching"], len(FakeBackend.launched)), ("STALLED", None, 1))
        self.assertIn("launch failed: timed out", rec["reason"])

    def test_an_error_that_proves_nothing_started_takes_the_mark_off_at_once(self):
        with mock.patch.object(FakeBackend, "launch", side_effect=tempo_fleet.NotStarted("refused")):
            rec = tempo_fleet.launch(self.record(status="RELAUNCH"))
        self.assertEqual((rec["status"], rec["launching"]), ("STALLED", None))

    def unrecorded(self, **task):
        d = self.task("K-1")
        for k, v in task.items():
            self.state("set", d, f"--{k}", v)
        self.record(status="STARTING", launching=self.mark(age=400), terminal=None, session_id="sid-1")
        return d

    def test_a_task_the_unrecorded_run_left_on_a_question_waits_and_is_not_resumed(self):
        d = self.unrecorded()
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        tempo_fleet.update("K-1", pending="/tempo:resume T-001 yes, drop the table")  # words for an earlier question
        _, rec = self.look_at()
        self.assertEqual((rec["status"], rec["launching"], FakeBackend.launched), ("WAITING", None, []))
        self.assertIn("esc-1.md", rec["reason"])

    def test_words_that_went_in_after_the_load_stop_a_second_typing(self):
        rec = self.record(terminal="t1", status="WAITING")
        real = tempo_fleet.task_state

        def another_types(r):
            tempo_fleet.update("K-1", sending=time.time(), sending_words="first")
            return real(r)

        with mock.patch.object(tempo_fleet, "task_state", another_types):
            with self.assertRaises(tempo_fleet.Unsent):
                tempo_fleet.wake(rec, "second")
        self.assertEqual((FakeBackend.sent, tempo_fleet.load("K-1")["sending_words"]), ([], "first"))

    def test_a_failed_worker_is_told_before_its_ledger_row(self):
        said = []
        with mock.patch.object(tempo_fleet, "tell", lambda *a, **k: said.append("tell")), \
                mock.patch.object(tempo_fleet, "ledger", lambda *a: said.append("ledger")):
            tempo_fleet.tick(self.record(status="QUEUED", after=["GONE"]))
            tempo_fleet.end_no_folder(self.record(key="B", status="RUNNING"), "RUNNING", "")
        self.assertEqual(said, ["tell", "ledger", "tell", "ledger"])

    def test_a_task_the_unrecorded_run_finished_is_finished_not_built_again(self):
        self.unrecorded(stage="DONE")
        _, rec = self.look_at()
        self.assertEqual((rec["status"], rec["launching"], FakeBackend.launched), ("DONE", None, []))

    def test_a_task_the_unrecorded_run_left_is_resumed_in_its_session(self):
        self.unrecorded()
        seen = []
        with mock.patch.object(FakeBackend, "launch", lambda self, rec, argv, env: seen.append(argv) or
                               {"terminal": "t9", "name": "n"}):
            _, rec = self.look_at()
        argv = seen[0]
        self.assertEqual((argv[argv.index("--resume") + 1], argv[1], rec["session_id"], "--session-id" in argv),
                         ("sid-1", "/tempo:resume T-001", "sid-1", False))

    def test_a_headless_run_that_began_and_left_no_task_is_not_started_again(self):
        self.record(status="STARTING", launching=self.mark(age=400), terminal=None, backend="headless", log_offset=0)
        log = tempo_fleet.log_path("K-1", "jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("{}\n")
        with mock.patch.dict(tempo_fleet.IMPLS, {"headless": FakeBackend}):
            _, rec = self.look_at()
        self.assertEqual((rec["status"], FakeBackend.launched), ("STALLED", []))
        self.assertIn("left no task folder", rec["reason"])

    def resume(self, *words):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(tempo_fleet, "ensure_supervisor") as sup, \
                mock.patch.object(tempo_fleet, "allowed", lambda rec: True):
            try:
                code = tempo_fleet.cmd_resume(argparse.Namespace(key="K-1", words=list(words)))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue() + err.getvalue(), sup

    def test_a_resume_that_refuses_keeps_the_mark(self):
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        mark = self.mark()
        self.record(status="STALLED", launching=mark, terminal=None, task_dir=str(d), task="T-001")
        code, text, _ = self.resume()
        self.assertIn("waits on you", str(code))
        self.assertEqual((tempo_fleet.load("K-1")["launching"], "a new one starts" in text), (mark, False))
        code, text, _ = self.resume("take", "a")
        rec = tempo_fleet.load("K-1")
        self.assertEqual((code, rec["status"], rec["launching"], "a new one starts" in text),
                         (0, "RELAUNCH", None, True), text)

    def test_a_campaigns_resume_keeps_the_mark(self):
        self.record(status="STALLED", launching=self.mark(), terminal=None)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(tempo_fleet, "allowed", lambda r: True), \
                mock.patch.object(tempo_fleet, "ensure_supervisor"), \
                mock.patch.object(tempo_fleet, "wake", lambda rec, *a, **k: self.assertFalse(k["drop_mark"]) or rec):
            tempo_fleet.cmd_resume(argparse.Namespace(key="K-1", words=[], by="campaign:c1"))
        self.assertTrue(tempo_fleet.load("K-1")["launching"])

    def test_a_command_whose_write_is_refused_still_starts_the_supervisor(self):
        self.record(terminal="t1", status="STALLED")
        FakeBackend.after = staticmethod(self.refuse)
        code, text, sup = self.resume("go")
        self.assertEqual((code, sup.called), (5, True), text)

    def test_a_second_resume_types_nothing_while_the_first_words_are_unrecorded(self):
        self.record(terminal="t1", status="STALLED", sending=time.time() - 10)
        code, text, _ = self.resume("go")
        self.assertIn("NOT SENT", str(code))
        self.assertEqual(FakeBackend.sent, [])

    def test_a_send_that_may_have_gone_in_keeps_its_mark(self):
        rec = self.record(terminal="t1", status="WAITING")
        with mock.patch.object(FakeBackend, "send", side_effect=tempo_fleet.SentUnrecorded("may have been sent")):
            with self.assertRaises(tempo_fleet.SentUnrecorded):
                tempo_fleet.wake(rec, "go")
        self.assertTrue(tempo_fleet.load("K-1")["sending"])

    def test_repair_takes_typed_words_that_nobody_judges(self):
        self.record(terminal="t1", status="STALLED", sending=time.time() - 400)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tempo_fleet, "spawn_supervisor") as spawn:
            tempo_fleet.cmd_repair(argparse.Namespace())
        self.assertIn("REPAIRED: K-1", out.getvalue())
        spawn.assert_called_once_with("K-1")

    def test_repair_takes_a_session_that_could_not_be_looked_for(self):
        self.record(status="STALLED", launching=self.mark(), terminal=None)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(tempo_fleet, "spawn_supervisor") as spawn:
            tempo_fleet.cmd_repair(argparse.Namespace())
        spawn.assert_called_once_with("K-1")

    def test_a_marked_record_may_be_alive(self):
        self.assertTrue(tempo_fleet.worker_alive(self.record(launching=self.mark(), terminal=None)))

    def test_status_json_lists_a_record_that_cannot_be_read_by_key_alone(self):
        self.record(key="K-9")
        state_seed.break_record("fleet", "K-9")
        out = io.StringIO()
        args = argparse.Namespace(watch=False, wait=False, key=None, json=True, max=0)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            tempo_fleet.cmd_status(args)
        got = json.loads(out.getvalue())
        self.assertEqual([(sorted(x), x["key"], x["status"]) for x in got],
                         [(["key", "status", "unreadable"], "K-9", "UNREADABLE")])

    def refused_ledger(self, times):
        real, left = tempo_state.add_record, [times]

        def add(kind, rec):
            if left[0]:
                left[0] -= 1
                raise tempo_state.StoreError("busy")
            return real(kind, rec)

        return mock.patch.object(tempo_state, "add_record", add)

    def test_a_supervisor_repeats_a_refused_ledger_row(self):
        tempo_fleet.SUPERVISING = True
        rec = self.record(status="DONE")
        with self.refused_ledger(3), mock.patch.object(tempo_fleet, "poll_seconds", lambda *a: 0):
            tempo_fleet.ledger(rec, "DONE")
        self.assertEqual(len(tempo_state.records("ledger")), 1)

    def test_a_supervisor_gives_a_ledger_row_up_after_ten_minutes_and_logs_it(self):
        tempo_fleet.SUPERVISING = True
        rec = self.record(status="DONE")
        with self.refused_ledger(10 ** 6), mock.patch.object(tempo_fleet, "poll_seconds", lambda *a: 0), \
                mock.patch.object(tempo_fleet, "LEDGER_MAX", 0):
            tempo_fleet.ledger(rec, "DONE")
        self.assertIn("given up", tempo_fleet.log_path("K-1").read_text())
        self.assertIn("\tK-1\t", tempo_fleet.log_path("K-1").read_text())

    def test_a_command_prints_the_ledger_row_that_was_not_kept(self):
        rec = self.record(status="ABORTED")
        err = io.StringIO()
        with self.refused_ledger(1), contextlib.redirect_stderr(err):
            tempo_fleet.ledger(rec, "ABORTED")
        self.assertIn("\tK-1\t", err.getvalue())


class MessageFirst(Faked):
    def test_a_message_that_cannot_be_built_leaves_no_mark(self):
        rec = self.record(status="RELAUNCH")
        with mock.patch.object(tempo_fleet, "first_message", side_effect=tempo_state.StoreError("unreadable")):
            with self.assertRaises(tempo_state.StoreError):
                tempo_fleet.launch(rec)
        got = tempo_fleet.load("K-1")
        self.assertEqual((got["status"], got.get("launching"), FakeBackend.launched), ("RELAUNCH", None, []))


class Closing(Faked):
    def parked(self, **fields):
        return self.record(terminal="t1", status="WAITING", **fields)

    def close(self, rec, status="idle"):
        alive = [True]
        with mock.patch.object(FakeBackend, "probe", lambda self, r: {"alive": alive[0], "status": status}), \
                mock.patch.object(FakeBackend, "end", lambda self, r: (type(self).ended.append(r), alive.clear(),
                                                                      alive.append(False))):
            return tempo_fleet.close_parked(rec, "q")

    def test_a_session_being_closed_by_another_is_left_alone(self):
        self.assertFalse(self.close(self.parked(closing=time.time() - 5)))
        self.assertEqual(FakeBackend.ended, [])

    def test_the_record_is_judged_again_as_the_mark_goes_in(self):
        rec = self.parked()

        def probe(backend, r):
            tempo_fleet.update("K-1", sending=time.time())  # words started meanwhile
            return {"alive": True, "status": "idle"}

        with mock.patch.object(FakeBackend, "probe", probe):
            self.assertFalse(tempo_fleet.close_parked(rec, "q"))
        self.assertEqual(FakeBackend.ended, [])

    def test_the_mark_is_in_while_the_session_is_ended_and_its_result_is_repeated(self):
        tempo_fleet.SUPERVISING = True
        rec, seen, alive = self.parked(), [], [True]

        def end(backend, r):
            seen.append(tempo_fleet.load("K-1")["closing"])
            alive[0] = False
            self.refuse(2)

        with mock.patch.object(FakeBackend, "probe", lambda b, r: {"alive": alive[0], "status": "idle"}), \
                mock.patch.object(FakeBackend, "end", end), mock.patch.object(tempo_fleet, "poll_seconds", lambda *a: 0):
            self.assertTrue(tempo_fleet.close_parked(rec, "q"))
        self.assertTrue(seen[0])
        self.assertEqual((tempo_fleet.load("K-1")["closing"], self.refused), (None, 0))


class LaunchMark(Faked):
    def test_a_stop_that_came_in_launches_nothing(self):
        rec = self.record(status="RELAUNCH")
        tempo_fleet.update("K-1", stop=True)
        tempo_fleet.launch(rec)
        self.assertEqual(FakeBackend.launched, [])

    def test_the_queue_and_the_reset_take_the_slot_with_a_mark(self):
        seen = []
        real = tempo_fleet.launch

        def launch(rec, *a, **k):
            seen.append((rec.get("launching") or {}).get("step"))
            return real(rec, *a, **k)

        with mock.patch.object(tempo_fleet, "launch", launch):
            tempo_fleet.tick(self.record(status="QUEUED"))
        with mock.patch.object(tempo_fleet, "wake_after_limit",
                               lambda rec, *a, **k: seen.append((rec.get("launching") or {}).get("step")) or rec):
            tempo_fleet.tick(self.record(status="LIMIT", limit_until=time.time() - 1))
        self.assertEqual(seen, ["slot", "slot"])
        self.assertIsNone(tempo_fleet.load("K-1")["launching"])

    def test_a_slot_mark_goes_back_only_from_starting(self):
        for status, want in (("STARTING", "QUEUED"), ("BLOCKED", "BLOCKED")):
            with self.subTest(status):
                self.record(status=status, launching=self.mark(step="slot"))
                tempo_fleet.tick(tempo_fleet.load("K-1"))
                rec = tempo_fleet.load("K-1")
                self.assertEqual((rec["status"], rec["launching"]), (want, None))

    def test_the_second_launch_keeps_the_pending_words(self):
        self.record(status="STARTING", launching=self.mark(age=400), terminal=None, pending="the words")
        with mock.patch.object(tempo_fleet, "launch") as launch:
            tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(launch.call_args.args[1], "the words")

    def test_the_mark_clears_the_old_session_and_keeps_the_log_offset(self):
        log = tempo_fleet.log_path("K-1", "jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("old\n")
        seen = []
        FakeBackend.after = staticmethod(lambda: seen.append(tempo_fleet.load("K-1")))
        with mock.patch.dict(tempo_fleet.IMPLS, {"headless": FakeBackend}):
            tempo_fleet.launch(self.record(status="RELAUNCH", backend="headless", space="sp1"), "go")
        self.assertEqual((seen[0]["space"], seen[0]["log_offset"]), (None, 4))

    def test_the_result_of_a_followed_and_of_a_failed_launch_is_repeated(self):
        tempo_fleet.SUPERVISING = True
        with mock.patch.object(tempo_fleet, "poll_seconds", lambda *a: 0):
            rec = self.record(status="STALLED", launching=self.mark(), terminal=None)
            self.refuse(2)
            got = tempo_fleet.followed(rec, {"terminal": "t5", "name": "n"}, "go")
            self.assertEqual((got["status"], got["reason"], self.refused), ("RUNNING", None, 0))
            rec = self.record(status="STARTING", launching=self.mark(), terminal=None)
            self.refuse(2)
            got = tempo_fleet.stall_launch(rec, "launch failed: x")
            self.assertEqual((got["status"], self.refused), ("STALLED", 0))

    def test_a_supervisor_repeats_its_writes(self):
        self.record(status="DONE")
        seen = []
        with mock.patch.object(tempo_fleet, "_supervise", lambda *a: seen.append(tempo_fleet.SUPERVISING) or 0), \
                mock.patch.object(tempo_fleet.signal, "signal"):
            tempo_fleet.supervise("K-1")
        self.assertEqual((seen, tempo_fleet.SUPERVISING), ([True], False))

    def test_a_drop_is_judged_again_in_its_transaction(self):
        d = self.task("K-1")
        rec = self.record(status="STALLED", task_dir=str(d), task="T-001")
        self.state("drop", d, "--why", "x")
        real = tempo_fleet._change

        def change(key, fn):
            real(key, lambda cur: cur.update(run_id="run2"))  # another run was recorded meanwhile
            return real(key, fn)

        with mock.patch.object(tempo_fleet, "_change", change):
            got = tempo_fleet.settle_dropped(rec)
        self.assertEqual(got["status"], "STALLED")

    def test_no_launch_without_the_mark(self):
        rec = self.record(status="RELAUNCH")
        self.refuse()
        with self.assertRaises(tempo_state.StoreError):
            tempo_fleet.launch(rec)
        self.assertEqual(FakeBackend.launched, [])

    def test_the_mark_says_a_session_is_being_started_before_the_backend_is_called(self):
        seen = []
        FakeBackend.after = staticmethod(lambda: seen.append(tempo_fleet.load("K-1")))
        tempo_fleet.launch(self.record(status="RELAUNCH", terminal="t1", pid=7), "go")
        got = seen[0]
        self.assertEqual((got["status"], got["launching"]["step"], got["pending"], got["terminal"], got["pid"]),
                         ("STARTING", "run", "go", None, None))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["launching"], rec["terminal"], len(rec["runs"])), ("RUNNING", None, "t9", 1))

    def test_the_result_is_repeated_until_it_goes_in(self):
        tempo_fleet.SUPERVISING = True
        FakeBackend.after = staticmethod(lambda: self.refuse(3))
        rec = tempo_fleet.launch(self.record(status="RELAUNCH"))
        self.assertEqual((rec["status"], rec["terminal"], self.refused), ("RUNNING", "t9", 0))
        log = tempo_fleet.log_path("K-1").read_text()
        self.assertEqual(log.count("repeated at each poll"), 1)
        self.assertEqual(log.count("the write went in"), 1)

    def test_nothing_else_is_started_or_typed_meanwhile(self):
        tempo_fleet.SUPERVISING = True
        FakeBackend.after = staticmethod(lambda: self.refuse(5))
        tempo_fleet.launch(self.record(status="RELAUNCH"))
        self.assertEqual((len(FakeBackend.launched), FakeBackend.sent, FakeBackend.ended), (1, [], []))

    def test_a_session_that_is_found_is_followed(self):
        self.record(status="STARTING", launching=self.mark(), terminal=None)
        FakeBackend.found = ("found", {"terminal": "t5", "name": "n"})
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["terminal"], rec["launching"], FakeBackend.launched),
                         ("RUNNING", "t5", None, []))

    def test_none_found_launches_once(self):
        self.record(status="STARTING", launching=self.mark(age=400), terminal=None)
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(len(FakeBackend.launched), 1)
        self.assertIn("launching it again", tempo_fleet.log_path("K-1").read_text())

    def test_a_young_mark_is_not_none(self):
        self.record(status="STARTING", launching=self.mark(age=200), terminal=None)
        self.assertIsNotNone(tempo_fleet.tick(tempo_fleet.load("K-1")))
        self.assertEqual((FakeBackend.launched, tempo_fleet.load("K-1")["status"]), ([], "STARTING"))

    def test_not_known_starts_nothing(self):
        self.record(status="STARTING", launching=self.mark(age=400), terminal=None)
        FakeBackend.found = ("unknown", "the listing failed")
        self.assertIsNone(tempo_fleet.tick(tempo_fleet.load("K-1")))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["launching"]["step"], FakeBackend.launched), ("STALLED", "run", []))
        for part in ("the listing failed", "look-it-up", "resume K-1"):
            self.assertIn(part, rec["reason"])

    def test_a_slot_mark_queues_again(self):
        self.record(status="STARTING", launching=self.mark(step="slot"), terminal=None)
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["launching"], FakeBackend.launched), ("QUEUED", None, []))

    def test_a_launch_that_fails_is_looked_for(self):
        for found, status, marked in ((("none", None), "STARTING", True), (("unknown", "no answer"), "STARTING", True),
                                      (("found", {"terminal": "t5", "name": "n"}), "RUNNING", False)):
            with self.subTest(found[0]):
                FakeBackend.fail, FakeBackend.found = "timed out", found
                rec = tempo_fleet.launch(self.record(status="RELAUNCH"))
                self.assertEqual((rec["status"], bool(rec["launching"])), (status, marked))

    def test_status_repair_and_stop_say_it(self):
        self.record(status="STARTING", launching=self.mark(), terminal=None)
        self.assertIn("a session may run, started", self.fleet("status"))
        self.assertEqual(json.loads(self.fleet("status", "K-1", "--json"))["launching"]["step"], "run")
        with mock.patch.object(tempo_fleet, "sup_alive", lambda rec: True):
            self.assertIn("a session is being started since", tempo_fleet.line_of(tempo_fleet.load("K-1")))
        tempo_fleet.update("K-1", supervisor_pid=999999999)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tempo_fleet, "spawn_supervisor") as spawn:
            tempo_fleet.cmd_repair(argparse.Namespace())
        self.assertIn("REPAIRED: K-1 (STARTING): no session of its run was found", out.getvalue())
        spawn.assert_called_once_with("K-1")
        FakeBackend.found = ("unknown", "no answer")
        with contextlib.redirect_stdout(out):
            tempo_fleet.stop_one("K-1")
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["launching"]), ("ABORTED", None))
        self.assertIn("may still run: look with look-it-up", rec["reason"])

    def test_stop_ends_the_session_it_finds(self):
        self.record(status="STARTING", launching=self.mark(), terminal=None)
        FakeBackend.found = ("found", {"terminal": "t5", "name": "n"})
        with contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.stop_one("K-1")
        self.assertEqual(FakeBackend.ended, ["t5"])
        self.assertNotIn("may still run", tempo_fleet.load("K-1")["reason"])

    def test_a_person_resumes_a_stalled_mark(self):
        self.record(status="STALLED", launching=self.mark(), terminal=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tempo_fleet, "spawn_supervisor"):
            tempo_fleet.cmd_resume(argparse.Namespace(key="K-1", words=[]))
        self.assertIn("may still run", out.getvalue())
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["launching"]), ("RELAUNCH", None))

    def test_a_supervisor_that_ends_at_once_is_no_failure(self):
        self.record(status="WAITING", backend="headless")
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = 0

        def came_and_went(*a, **k):
            tempo_fleet.update("K-1", supervisor_ready=True, supervisor_pid=None)
            return proc

        with mock.patch.object(tempo_fleet.tempo_os, "spawn", came_and_went):
            self.assertEqual(tempo_fleet.spawn_supervisor("K-1"), 4242)

    def test_a_key_used_again_is_a_new_record_and_the_ended_one_stays(self):
        self.record(status="DONE")
        tempo_state.new_record("fleet", "K-1", {"key": "K-1", "status": "QUEUED"})
        with tempo_state._backend().read() as db:
            rows = db.all("SELECT status, replaced_at FROM fleets WHERE name = 'K-1' ORDER BY replaced_at IS NULL")
        self.assertEqual([(r["status"], r["replaced_at"] is None) for r in rows], [("DONE", False), ("QUEUED", True)])

    def test_the_slot_stays_taken(self):
        self.record(key="A", status="STALLED", launching=self.mark(), terminal=None)
        rec = self.record(key="B", status="QUEUED", cap=1)
        self.assertIn("slot: 1 of 1", tempo_fleet.slot_wait(rec))


class Looks(Base):
    def terms(self, **terms):
        put(self.fake / "hc.json", json.dumps({"next": 9, "sent": [], "down": False, "terms": {
            t: {"address": t, "labels": labels, "state": "live"} for t, labels in terms.items()}}))

    def space(self, *terminals, name="tempo: K-1"):
        self.herdr_up(spaces={"sp1": {"name": name, "terminal": terminals[0], "extra": list(terminals[1:])}})

    def test_an_unlabelled_terminal_in_the_workers_space_cannot_be_told(self):
        rec = self.record(status="STARTING", run_id="run7")
        self.terms(t1={})
        self.space("t1")
        kind, why = tempo_fleet.Hc().look(rec)
        self.assertEqual((kind, "without a run label" in why), ("unknown", True), why)
        self.space("t1", name="K-1")  # a space you opened for the ticket is not the worker's
        self.assertEqual(tempo_fleet.Hc().look(rec), ("none", None))
        self.terms(t1={"tempo-fleet-run": "other"})  # another run's label: not this run's
        self.space("t1")
        self.assertEqual(tempo_fleet.Hc().look(rec), ("none", None))

    def test_spaces_that_cannot_be_listed_cannot_be_told(self):
        rec = self.record(status="STARTING", run_id="run7")
        self.terms()
        self.herdr_up(ls_down=True)
        self.assertEqual(tempo_fleet.Hc().look(rec)[0], "unknown")

    def test_the_space_of_a_found_terminal_is_recorded(self):
        rec = self.record(status="STARTING", run_id="run7")
        self.terms(t1={"tempo-fleet-run": "run7"})
        self.space("t1")
        self.assertEqual(tempo_fleet.Hc().look(rec)[1]["space"], "sp1")

    def test_a_listing_without_labels_asks_for_each_terminal(self):
        rec = self.record(status="STARTING", run_id="run7")

        def answer(listing, got):
            def run(cmd, **kw):
                if cmd[1] == "ls":
                    return subprocess.CompletedProcess(cmd, 0, json.dumps({"terminals": listing}), "")
                return got[cmd[2]]

            return run

        def done(out="", code=0, err=""):
            return subprocess.CompletedProcess([], code, out, err)

        listing = [{"address": "t1"}, {"address": "t2"}]
        gone = done(code=3, err='{"error": {"kind": "not_found"}}')
        mine = done(json.dumps({"labels": {"tempo-fleet-run": "run7"}}))
        for got, want in (({"t1": gone, "t2": mine}, "found"), ({"t1": done(code=1, err="busy"), "t2": mine}, "unknown"),
                          ({"t1": gone, "t2": gone}, "none")):
            with self.subTest(want=want), mock.patch.object(tempo_fleet, "run", answer(listing, got)), \
                    mock.patch.object(tempo_fleet.tempo_os, "which", lambda name: None):
                self.assertEqual(tempo_fleet.Hc().look(rec)[0], want)
        with mock.patch.object(tempo_fleet, "run", lambda cmd, **kw: done(code=1, err="down")):
            self.assertEqual(tempo_fleet.Hc().look(rec)[0], "unknown")

    def test_tmux_that_cannot_be_asked_or_a_session_without_a_tag_cannot_be_told(self):
        rec = self.record(status="STARTING", run_id="run7", backend="tmux")
        name = tempo_fleet.Tmux.term_name("K-1")
        put(self.fake / "tmux.json", json.dumps({"sent": [], "absent": False, "sessions": {
            name: {"opts": {}, "screen": ""}}}))
        kind, why = tempo_fleet.Tmux().look(rec)
        self.assertEqual((kind, f"tmux kill-session -t ={name}" in why), ("unknown", True), why)
        with self.assertRaisesRegex(tempo_fleet.NotStarted, "kill-session"):
            tempo_fleet.Tmux().launch(rec, ["claude"], {})

        def run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 127 if "show-options" in cmd else 0, "", "timed out")

        with mock.patch.object(tempo_fleet, "run", run):
            self.assertEqual(tempo_fleet.Tmux().look(rec)[0], "unknown")

    def test_tmux_makes_the_session_and_its_tags_in_one_command(self):
        rec = self.record(status="STARTING", run_id="run7", backend="tmux")
        tempo_fleet.Tmux().launch(rec, ["claude", "do this;"], {})
        calls = [json.loads(x) for x in (self.fake / "tmux-calls.txt").read_text().splitlines()]
        made = [c for c in calls if c[0] == "new-session"]
        self.assertEqual((len(made), made[0].count("set-option"), "do this\\;" in made[0]), (1, 2, True), calls)
        self.assertEqual(tempo_fleet.Tmux().look(rec)[0], "found")

    def test_the_look_command_on_windows_is_one_windows_has(self):
        rec = {"key": "K-1", "session_id": "sid-7"}
        with mock.patch.object(tempo_fleet.tempo_os, "WINDOWS", True):
            text = tempo_fleet.Headless().look_command(rec)
        self.assertEqual((text.startswith("powershell"), "sid-7" in text, "grep" in text), (True, True, False))

    def test_a_send_that_does_not_answer_may_have_gone_in(self):
        for backend, call in (("hc", "send"), ("tmux", "send-keys")):
            with self.subTest(backend):
                rec = {"key": "K-1", "terminal": "t1"}

                def run(cmd, **kw):
                    return subprocess.CompletedProcess(cmd, 127, "", "timed out")

                impl = tempo_fleet.IMPLS[backend]
                with mock.patch.object(tempo_fleet, "run", run), \
                        mock.patch.object(impl, "info", lambda self, rec: {"state": "live"}), \
                        mock.patch.object(tempo_fleet.Hc, "status", lambda self, info: "idle", create=True):
                    with self.assertRaisesRegex(tempo_fleet.SentUnrecorded, "may have been sent"):
                        impl().send(rec, "go")

    def test_hc_and_tmux_find_the_run_by_its_tag(self):
        self.herdr_up()
        rec = self.record(status="STARTING", run_id="run7")
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "down": False, "terms": {
            "t1": {"address": "t1", "labels": {"tempo-fleet-run": "run7"}, "state": "live"}}}))
        self.assertEqual(tempo_fleet.Hc().look(rec), ("found", {"terminal": "t1", "name": "tempo-fleet-" + "k-1-"
                                                              + tempo_fleet.term_name("K-1", True)[-8:],
                                                              "space": None}))
        self.assertEqual(tempo_fleet.Hc().look({**rec, "run_id": "other"}), ("none", None))
        name = tempo_fleet.Tmux.term_name("K-1")
        self.assertEqual(tempo_fleet.Tmux().look(rec), ("none", None))
        put(self.fake / "tmux.json", json.dumps({"sent": [], "absent": False, "sessions": {
            name: {"opts": {"@tempo-fleet-run": "run7"}, "screen": ""}}}))
        self.assertEqual(tempo_fleet.Tmux().look(rec), ("found", {"terminal": name, "name": name}))
        put(self.fake / "tmux.json", json.dumps({"sent": [], "absent": True, "sessions": {}}))
        self.assertEqual(tempo_fleet.Tmux().look(rec)[0], "unknown")

    def test_headless_finds_the_run_by_its_session_id(self):
        rec = {"key": "K-1", "session_id": "sid-7", "run_id": "r"}
        own = {os.getpid(): {"command": "python"}}
        for table, want in ((own, ("none", None)), ({}, "unknown"),
                            ({**own, 42: {"command": "claude -p --session-id sid-7"}},
                             ("found", {"terminal": "42", "pid": 42}))):
            with mock.patch.object(tempo_procs, "snapshot", lambda: table):
                got = tempo_fleet.Headless().look(rec)
                self.assertEqual(got[0] if want == "unknown" else got, want)


class TypedWords(Faked):
    def test_nothing_is_typed_without_the_mark(self):
        rec = self.record(terminal="t1")
        self.refuse()
        with self.assertRaisesRegex(tempo_fleet.Unsent, "nothing was sent"):
            tempo_fleet.wake(rec, "go")
        self.assertEqual(FakeBackend.sent, [])

    def test_words_are_typed_once(self):
        self.record(terminal="t1", sending=time.time() - 10)
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertTrue(tempo_fleet.load("K-1")["sending"])
        tempo_fleet.update("K-1", sending=time.time() - 400)
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["sending"], FakeBackend.sent), ("RUNNING", None, []))

    def test_an_old_mark_on_an_idle_session_stalls(self):
        self.record(terminal="t1", sending=time.time() - 400)
        with mock.patch.object(FakeBackend, "probe", lambda self, rec: {"alive": True, "status": "idle"}):
            tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["sending"]), ("STALLED", None))
        self.assertIn("words may have been typed", rec["reason"])

    def test_a_command_says_sent_and_not_recorded(self):
        self.record(terminal="t1", status="WAITING")
        FakeBackend.after = staticmethod(self.refuse)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(tempo_fleet.cmd_answer(argparse.Namespace(key="K-1", text=["yes"])), 5)
        self.assertIn("the words were sent and not recorded", err.getvalue())
        self.assertEqual(len(FakeBackend.sent), 1)

    def test_a_supervisor_repeats_the_write_after_the_typing(self):
        tempo_fleet.SUPERVISING = True
        FakeBackend.after = staticmethod(lambda: self.refuse(2))
        rec = tempo_fleet.wake(self.record(terminal="t1"), "go")
        self.assertEqual((rec["sending"], len(FakeBackend.sent), self.refused), (None, 1, 0))

    def test_no_words_into_a_session_that_is_being_closed(self):
        rec = self.record(terminal="t1", status="WAITING", closing=time.time() - 5)
        out = tempo_fleet.wake(rec, "go")
        self.assertEqual((out["status"], FakeBackend.sent), ("RELAUNCH", []))


class UnreadableRecords(Base):
    def broken(self):
        self.record(key="K-1", status="WAITING")
        self.record(key="K-2", status="DONE")
        state_seed.break_record("fleet", "K-1")

    def test_status_names_it_and_lists_the_others(self):
        self.broken()
        for out in (self.fleet("status"), self.fleet("status", "K-1")):
            self.assertIn("K-1  UNREADABLE", out)
            self.assertIn("the stored record is damaged", out)
            self.assertIn("db export --partial <file>", out)
        self.assertIn("K-2  DONE", self.fleet("status"))
        self.assertNotIn("no worker K-1", self.fleet("status", "K-1", "--json", code=1))
        r = subprocess.run([PY, str(SCRIPTS / "tempo_fleet.py"), "status", "--json"], capture_output=True, text=True,
                           env=self.env, timeout=120)
        self.assertEqual([(x["key"], x["status"] == "UNREADABLE") for x in json.loads(r.stdout)],
                         [("K-2", False), ("K-1", True)])

    def test_start_is_refused_and_changes_nothing(self):
        self.broken()
        self.fleet("start", "K-1", "--repo", self.repo, "--", "again", code=1)
        self.assertIn("K-1  UNREADABLE", self.fleet("status", "K-1"))
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.fake / "hc.json").exists())

    def test_its_slot_counts_as_taken(self):
        self.broken()
        rec = self.record(key="K-3", status="QUEUED", cap=1, repo=str(self.tmp / "other"))
        self.assertIn("slot: 1 of 1 tasks running (K-1)", tempo_fleet.slot_wait(rec))

    def test_stop_all_repair_and_the_watcher_name_it(self):
        self.broken()
        self.assertIn("K-1  UNREADABLE", self.fleet("stop", "--all", code=1))
        self.assertIn("K-1  UNREADABLE", self.fleet("repair"))
        lines, live = tempo_fleet.watch_step({}, time.time())
        self.assertIn("K-1  UNREADABLE", "\n".join(lines))
        self.assertTrue(live)


class OneSupervisor(Base):
    """One supervisor per worker: claimed in one transaction, and every write of a supervisor needs the record to name
    it still."""

    def supervise(self):
        out = open(self.tmp / f"sup-{time.monotonic_ns()}.txt", "w")
        self.addCleanup(out.close)
        p = subprocess.Popen([PY, str(SCRIPTS / "tempo_fleet.py"), "_supervise", "K-1"], env=self.env, stdout=out,
                             stderr=subprocess.STDOUT, start_new_session=True)

        def end():
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
            p.wait(10)

        self.addCleanup(end)
        return p

    def queued(self):
        self.record(status="QUEUED", supervisor_pid=None, session_id=None, run_id=None, terminal=None)
        put(self.fake / "hc.json", json.dumps({"next": 1, "terms": {}, "sent": [], "down": False}))

    def test_two_supervisors_on_one_record_start_one_session(self):
        for round_ in range(4):
            with self.subTest(round_):
                self.queued()
                both = [self.supervise(), self.supervise()]
                self.eventually(lambda: any(p.poll() is not None for p in both), timeout=60)
                rec = self.until("K-1", {"RUNNING"})
                time.sleep(1)
                alive = [p for p in both if p.poll() is None]
                self.assertEqual([p.pid for p in alive], [rec["supervisor_pid"]])
                self.assertEqual(len(self.hc()["terms"]), 1)
                self.assertEqual(len(rec["runs"]), 1)
                for p in alive:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait(10)

    def test_a_second_queue_step_during_the_first_launch_launches_nothing(self):
        self.queued()
        stale = tempo_fleet.load("K-1")
        launched = []

        class Once(FakeBackend):
            def launch(self, rec, argv, env):
                launched.append(rec["run_id"])
                if len(launched) == 1:
                    tempo_fleet.queue_step(dict(stale))
                return {"terminal": "t1", "name": "n"}

        with mock.patch.dict(tempo_fleet.IMPLS, {"hc": Once}):
            tempo_fleet.queue_step(tempo_fleet.load("K-1"))
        self.assertEqual(len(launched), 1)

    def test_a_queue_step_never_brings_back_an_ended_worker(self):
        self.queued()
        stale = tempo_fleet.load("K-1")
        tempo_fleet.update("K-1", status="ABORTED")
        FakeBackend.reset()
        with mock.patch.dict(tempo_fleet.IMPLS, {"hc": FakeBackend}):
            tempo_fleet.queue_step(stale)
            tempo_fleet.launch(stale)
        self.assertEqual((FakeBackend.launched, tempo_fleet.load("K-1")["status"]), ([], "ABORTED"))

    def owned(self, pid):
        return mock.patch.object(tempo_fleet, "OWNER", {"key": "K-1", "pid": pid, "start": "s"})

    def test_a_supervisor_the_record_no_longer_names_writes_launches_and_types_nothing(self):
        FakeBackend.reset()
        rec = self.record(terminal="t1", supervisor_pid=111, supervisor_start="s")
        with mock.patch.dict(tempo_fleet.IMPLS, {"hc": FakeBackend}), self.owned(222):
            for act in (lambda: tempo_fleet.update("K-1", reason="mine"), lambda: tempo_fleet.launch(dict(rec)),
                        lambda: tempo_fleet.wake(dict(rec), "go")):
                with self.assertRaises(tempo_fleet.Deposed):
                    act()
        self.assertEqual((FakeBackend.launched, FakeBackend.sent, FakeBackend.ended), ([], [], []))
        self.assertIsNone(tempo_fleet.load("K-1")["reason"])
        with self.owned(111):
            self.assertEqual(tempo_fleet.update("K-1", reason="mine")["reason"], "mine")

    def test_a_live_supervisor_keeps_its_claim_and_a_dead_one_loses_it(self):
        self.record(status="QUEUED", supervisor_pid=4141)
        with mock.patch.object(tempo_fleet, "sup_judged", lambda rec: True):
            self.assertIsNone(tempo_fleet.claim("K-1"))
        with mock.patch.object(tempo_fleet, "sup_judged", lambda rec: None):
            self.assertIsNone(tempo_fleet.claim("K-1"))  # one that cannot be judged counts as alive
        with mock.patch.object(tempo_fleet, "sup_judged", lambda rec: False):
            self.assertEqual(tempo_fleet.claim("K-1")["pid"], os.getpid())

    def test_a_ps_that_times_out_is_no_dead_supervisor(self):
        rec = self.record(supervisor_pid=os.getpid())
        with mock.patch.object(tempo_fleet, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 127, "", "x")):
            self.assertIsNone(tempo_fleet.sup_judged(rec))
            self.assertTrue(tempo_fleet.sup_alive(rec))
            self.assertFalse(tempo_fleet.orphaned(rec))

    def test_a_pid_with_another_start_token_is_not_the_supervisor(self):
        rec = self.record(supervisor_pid=os.getpid(), supervisor_start="another")
        self.assertIs(tempo_fleet.sup_judged(rec), False)

    def test_a_spawn_clears_no_claim(self):
        self.record(status="RUNNING", supervisor_pid=4141)
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = 0
        with mock.patch.object(tempo_fleet.tempo_os, "spawn", return_value=proc), \
                mock.patch.object(tempo_fleet, "sup_alive", lambda rec: True):
            tempo_fleet.spawn_supervisor("K-1")  # the spawned one yields to the live one: no failure
        self.assertEqual(tempo_fleet.load("K-1")["supervisor_pid"], 4141)


class Hc(Base):
    def test_a_question_is_noticed_notified_and_the_answer_typed_into_the_session(self):
        self.notifier_on()
        self.fleet("start", "PD-2", "--repo", self.repo, "--", "add a thing")
        d = self.task("PD-2")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.set_hc("t1", status="done")
        rec = self.until("PD-2", {"WAITING"})
        self.assertIn(f"TEMPO WAITING: T-001 TRIAGE {d.as_posix()}/esc-1.md", rec["reason"])
        self.eventually(lambda: ASKED in self.notes())
        self.assertEqual(self.notes().count(ASKED), 1)  # the notifier's alert: one message per wait
        self.assertIn("TEMPO T-001", self.notes())
        out = self.fleet("status", "--wait", "PD-2")
        self.assertIn("PD-2  WAITING  T-001", out)
        self.assertIn("TEMPO WAITING: T-001 TRIAGE", out)
        out = self.fleet("answer", "PD-2", "--", "take option a")
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 take option a"]])
        self.assertEqual(tempo_fleet.load("PD-2")["status"], "RUNNING")
        # #200: no watcher runs, so the last line gives the fleet watcher's whole command to start
        self.assertEqual(out.strip().splitlines()[-1], NO_WATCHER)
        self.state("wait", d, "--clear")
        self.state("set", d, "--pr", "https://github.com/o/r/pull/3")
        self.state("set", d, "--stage", "DONE")
        rec = self.until("PD-2", {"DONE"})
        waits = [json.loads(x) for x in (self.fake / "hc-calls.txt").read_text().splitlines() if '"wait"' in x]
        self.assertTrue(waits and waits[0][:2] == ["wait", "t1"], waits)  # a working session is waited on, not polled
        self.eventually(lambda: tempo_state.records("ledger"))
        self.assertNotIn("t1", self.hc()["terms"])  # a DONE session ends; its conversation stays resumable
        row = self.ledger_lines()
        self.assertEqual(row[0].split("\t")[:3], ["ended", "key", "task"])
        cells = row[1].split("\t")
        self.assertEqual((cells[1], cells[2], cells[7], cells[13]), ("PD-2", "T-001", "DONE", "https://github.com/o/r/pull/3"))
        self.eventually(lambda: "T-001 DONE: https://github.com/o/r/pull/3" in self.notes())

    def test_an_answered_question_is_not_reported_again_while_the_resume_catches_up(self):
        self.notifier_on()
        # The resume typed into the session syncs the base before it clears the wait: state.json still shows the
        # question for a while. That must not flip the worker back to WAITING, notify you again or take a second answer.
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "done", "turn": 3, "screen": ""}}}))
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        rec = self.record(terminal="t1", runs=[{"start": time.time() - 60}])
        tempo_fleet.tick(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        self.assertEqual(self.notes().count(ASKED), 1)
        tempo_fleet.wake(tempo_fleet.load("K-1"), "take a")  # what `answer` does
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 take a"]])
        for status in ("working", "idle"):  # the session works on the resume, then sits between turns
            self.set_hc("t1", status=status)
            tempo_fleet.tick(tempo_fleet.load("K-1"))
            self.assertEqual(tempo_fleet.load("K-1")["status"], "RUNNING", status)
        self.assertEqual(self.notes().count(ASKED), 1)
        self.fleet("answer", "K-1", "--", "again")  # a running interactive worker takes a new decision
        self.assertEqual(len(self.hc()["sent"]), 2)
        # A new question (another file) is reported as usual.
        (d / "esc-2.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-2.md")
        self.set_hc("t1", status="done")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIn("esc-2.md", rec["reason"])
        self.assertIsNone(rec.get("answered"))
        self.assertEqual(self.notes().count(ASKED), 2)
        # Once the wait clears, the marker goes, so the same file asked again later counts again.
        tempo_fleet.wake(rec, "take b")
        self.state("wait", d, "--clear")
        self.set_hc("t1", status="idle")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertIsNone(tempo_fleet.load("K-1").get("answered"))

    def test_a_retry_note_is_no_answer_to_the_open_question(self):
        self.notifier_on()
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "done", "turn": 3, "screen": ""}}}))
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        rec = self.record(terminal="t1", runs=[{"start": time.time() - 60}])
        tempo_fleet.tick(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        note = "retry: The campaign retries this task after it failed: x. Find what failed and continue."
        tempo_fleet.wake(tempo_fleet.load("K-1"), note)
        self.assertEqual(self.hc()["sent"], [["t1", f"/tempo:resume T-001 {note}"]])
        rec = tempo_fleet.load("K-1")
        self.assertIsNone(rec.get("answered"))
        self.assertIsNone(rec.get("answer"))
        tempo_fleet.wake(rec, "yes")
        rec = tempo_fleet.load("K-1")
        self.assertIsNotNone(rec.get("answered"))
        self.assertEqual(rec.get("answer"), "yes")

    def test_an_answer_that_opens_with_a_reserved_word_is_still_the_answer(self):  # #247
        for words, sent in (("retry: the second option", "answer: retry: the second option"),
                            ("Drop the second criterion", "answer: Drop the second criterion"),
                            ("ci-verdict: fine", "answer: ci-verdict: fine"), ("dropdown it is", "dropdown it is"),
                            ("retry it", "retry it"), ("build", "build")):
            self.assertEqual(tempo_fleet.as_answer(words), sent)
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "done", "turn": 3, "screen": ""}}}))
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.record(terminal="t1", status="WAITING", task="T-001", task_dir=str(d))
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["answer", "K-1", "--", "retry: the second option"])
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 answer: retry: the second option"]])
        rec = tempo_fleet.load("K-1")
        self.assertIsNotNone(rec.get("answered"))
        self.assertEqual(rec["answer"], "answer: retry: the second option")

    def test_an_answer_that_starts_a_new_session_is_not_reported_again_either(self):
        self.notifier_on()
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {}}))
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        rec = self.record(status="WAITING", task="T-001", task_dir=str(d))
        rec = tempo_fleet.wake(rec, "take a")  # no live session: the answer relaunches
        self.assertEqual(rec["status"], "RELAUNCH")
        tempo_fleet.tick(rec)
        self.assertIn("/tempo:resume T-001 take a", self.hc()["terms"]["t2"]["argv"])
        self.set_hc("t2", status="idle")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RUNNING")
        self.assertNotIn(ASKED, self.notes())

    def test_a_terminal_without_this_runs_labels_is_never_typed_into_or_ended(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "someone-else"}, "state": "live",
            "status": "done", "turn": 3, "screen": ""}}}))
        rec = self.record(terminal="t1", status="WAITING")
        with self.assertRaises(tempo_fleet.NotOurs):
            tempo_fleet.Hc().send(rec, "hello")
        with self.assertRaises(tempo_fleet.NotOurs):
            tempo_fleet.Hc().end(rec)
        out = self.fleet("stop", "K-1")
        self.assertIn("left the session alone", out)
        calls = [json.loads(x)[0] for x in (self.fake / "hc-calls.txt").read_text().splitlines()]
        self.assertNotIn("send", calls)
        self.assertNotIn("kill", calls)
        self.assertNotIn("rm", calls)
        self.assertEqual(self.hc()["terms"]["t1"]["state"], "live")

    def test_a_usage_limit_on_screen_waits_for_the_reset_then_resumes_in_the_session(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "done", "turn": 4, "screen": "some work\n\nYou've hit your limit · resets 3pm (UTC)\n"}}}))
        d = self.task("K-1")
        rec = self.record(terminal="t1", runs=[{"start": time.time() - 60}],
                          fleet={**tempo_fleet.DEFAULTS, "limit_wait_minutes": 0, "limit_max_hours": 48})
        tempo_fleet.tick(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "LIMIT")
        self.assertGreater(rec["limit_until"], time.time())  # 3pm UTC, today or tomorrow
        self.assertEqual(rec["limits_hit"], 1)
        tempo_fleet.update("K-1", limit_until=time.time() - 1)  # the reset came
        self.set_hc("t1", screen="")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001"]])
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RUNNING")
        self.assertTrue(d.exists())

    def test_an_ended_session_that_waits_on_you_is_waiting_even_with_a_limit_on_screen(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "exited",
            "status": "done", "turn": 4, "screen": "some work\n\nYou've hit your limit · resets 3pm (UTC)\n"}}}))
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation: COSTLY\n")
        self.state("wait", d, "esc-1.md")
        rec = self.record(terminal="t1", runs=[{"start": time.time() - 60}], task="T-001", task_dir=str(d),
                          fleet={**tempo_fleet.DEFAULTS, "limit_wait_minutes": 0, "limit_max_hours": 48})
        self.assertIsNone(tempo_fleet.tick(rec))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIn("the answer starts a new one", rec["reason"])
        self.assertEqual(rec.get("limits_hit") or 0, 0)
        self.assertEqual(self.hc()["sent"], [])

    def test_a_limit_past_the_cap_or_the_retries_stops_for_you(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": "Claude usage limit reached.\n"}}}))
        rec = self.record(terminal="t1", fleet={**tempo_fleet.DEFAULTS, "limit_wait_minutes": 600, "limit_max_hours": 1})
        self.assertIsNone(tempo_fleet.tick(rec))
        self.assertIn("past the 1 h cap", tempo_fleet.load("K-1")["reason"])
        # when that limit resets, for a campaign that resumes the worker then (no reset read: the 600 min wait)
        self.assertAlmostEqual(tempo_fleet.load("K-1")["limit_reset_at"], time.time() + 600 * 60, delta=60)
        rec = self.record(terminal="t1", limit_retries_used=4)
        tempo_fleet.tick(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STALLED")
        self.assertIn("gave up after 4", tempo_fleet.load("K-1")["reason"])
        self.assertIsNone(tempo_fleet.load("K-1")["limit_reset_at"])  # the screen gave no reset time

    def test_on_limit_exit_0_resumes_at_once(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": "Claude usage limit reached.\n"}}}))
        mark = self.tmp / "switched"
        rec = self.record(terminal="t1", fleet={**tempo_fleet.DEFAULTS, "limit_wait_minutes": 300,
                                                "on_limit": f"echo $TEMPO_FLEET_KEY > {mark}"})
        tempo_fleet.tick(rec)
        self.assertEqual(mark.read_text().strip(), "K-1")
        self.assertLessEqual(tempo_fleet.load("K-1")["limit_until"], time.time())

    def test_a_blocked_session_and_a_quiet_one_are_reported_not_answered(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "blocked", "turn": 1, "screen": "Allow this?"}}}))
        rec = self.record(terminal="t1")
        tempo_fleet.tick(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "BLOCKED")
        self.assertIn("hc attach t1", tempo_fleet.load("K-1")["reason"])
        self.assertEqual(self.hc()["sent"], [])
        self.set_hc("t1", status="idle", screen="")
        rec = self.record(terminal="t1", launched=time.time() - 7200,
                          fleet={**tempo_fleet.DEFAULTS, "stall_minutes": 30})
        tempo_fleet.tick(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "FAILED")  # quiet with no task folder (#281)
        self.assertEqual(self.hc()["sent"], [])

    def test_hc_get_gives_status_as_an_object_and_the_fleet_reads_its_state(self):
        # `hc get --json` nests the agent status ({"app": ..., "state": "working"}); `hc ls --json` does not.
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "working", "turn": 4, "screen": "+ // when the limit is hit the window resets at 0\n"}}}))
        got = json.loads(subprocess.run(["hc", "get", "t1", "--json"], capture_output=True, text=True,
                                        env=self.env).stdout)
        self.assertEqual(got["status"], {"app": "claude-code", "state": "working"})
        self.assertEqual(tempo_fleet.Hc.status({"status": "blocked"}), "blocked")  # the hc ls shape
        rec = self.record(terminal="t1", runs=[{"start": time.time() - 7200}], launched=time.time() - 7200,
                          fleet={**tempo_fleet.DEFAULTS, "stall_minutes": 30})
        self.assertEqual(tempo_fleet.Hc().probe(rec)["status"], "working")
        # a session working for two hours without a state write is not stalled, and limit-like output is no limit
        tempo_fleet.tick(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["reason"]), ("RUNNING", None))
        self.assertGreater(rec["last_working"], time.time() - 60)
        self.assertEqual(rec.get("limits_hit") or 0, 0)
        calls = [json.loads(x)[0] for x in (self.fake / "hc-calls.txt").read_text().splitlines()]
        self.assertIn("wait", calls)
        self.assertNotIn("read", calls)
        self.assertEqual(self.hc()["sent"], [])
        # a dialog in the session: BLOCKED, and nothing is typed into it
        self.set_hc("t1", status="blocked")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "BLOCKED")
        with self.assertRaisesRegex(RuntimeError, "shows a dialog"):
            tempo_fleet.Hc().send(tempo_fleet.load("K-1"), "hello")
        self.assertEqual(self.hc()["sent"], [])

    def test_ci_wait_in_a_live_session_holds_no_slot(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "done", "turn": 9, "screen": ""}}}))
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        tempo_fleet.tick(self.record(terminal="t1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "CI-WAIT")
        self.assertNotIn("CI-WAIT", tempo_fleet.SLOT)
        self.assertEqual(rec["runs"], [])

    def test_an_idle_ci_wait_session_whose_screen_talks_about_limits_is_no_usage_limit(self):
        screen = ("⏺ CI-WAIT: watching PR 7. Spec D-2: per-user limit, counter resets at 0:00 UTC.\n"
                  "⏺ The export retries when the API rate limit resets.\n> ")
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 9, "screen": screen}}}))
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        tempo_fleet.tick(self.record(terminal="t1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "CI-WAIT")
        self.assertEqual(rec.get("limits_hit") or 0, 0)
        self.assertIsNone(tempo_fleet.limit_until())
        self.assertEqual(self.hc()["sent"], [])
        # a real banner at the end of a parked screen is a limit: the watcher's verdict woke the session and the
        # account refused that turn, so nothing else would ever run it. Its reset resumes the task (resume 4.2
        # watches again and gets the same verdict).
        self.set_hc("t1", screen="● Background command \"tempo_ci watch\" completed\n  ⎿  RED: build\n\n"
                                 "⎿  You've hit your limit · resets 3pm (UTC)\n")
        rec = tempo_fleet.load("K-1")
        rec["fleet"]["limit_max_hours"] = 48
        tempo_fleet._save(rec)
        tempo_fleet.tick(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["limits_hit"]), ("LIMIT", 1))
        self.assertIsNotNone(tempo_fleet.limit_until())
        self.set_hc("t1", screen="")
        tempo_fleet.tick(tempo_fleet.update("K-1", limit_until=time.time() - 1, task="T-001", task_dir=str(d)))
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001"]])


    def test_a_session_that_ended_before_the_task_folder_existed_starts_again_from_its_request(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "exited",
            "status": "done", "turn": 1, "screen": ""}}}))
        rec = self.record(terminal="t1", runs=[{"start": time.time() - 60}])
        self.assertIsNone(tempo_fleet.tick(rec))
        self.assertIn("run ended with no task folder: the session ended", tempo_fleet.load("K-1")["reason"])
        rec = tempo_fleet.wake(tempo_fleet.load("K-1"))  # a bare resume
        self.assertEqual(rec["status"], "RELAUNCH")
        tempo_fleet.tick(rec)
        argv = self.hc()["terms"]["t2"]["argv"]
        self.assertIn("/tempo:feature --auto --no-explain add a thing", argv)
        self.assertNotIn("continue", argv)
        # With words: the request again, the words after it.
        self.set_hc("t2", state="exited")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        tempo_fleet.tick(tempo_fleet.wake(tempo_fleet.load("K-1"), "use the v2 endpoint"))
        self.assertIn("/tempo:feature --auto --no-explain add a thing use the v2 endpoint", self.hc()["terms"]["t3"]["argv"])

    def test_a_live_session_before_the_task_folder_existed_is_nudged_in_place(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 1, "screen": ""}}}))
        rec = self.record(terminal="t1", status="STALLED")
        tempo_fleet.wake(rec)
        self.assertEqual(self.hc()["sent"], [["t1", "continue"]])

    def test_the_same_gate_asked_again_after_an_answer_is_reported_again(self):
        self.notifier_on()
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 3, "screen": ""}}}))
        d = self.task("K-1")
        (d / "plan.md").write_text("# Plan\n")
        self.state("wait", d, "plan.md")
        rec = self.record(terminal="t1", runs=[{"start": time.time() - 60}])
        tempo_fleet.tick(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        self.fleet("answer", "K-1", "--", "change the endpoint name")
        # Within one turn the session takes the answer, reworks the plan and asks GATE-PLAN again.
        self.state("wait", d, "--clear")
        self.state("wait", d, "plan.md")
        for _ in range(2):
            tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIn("plan.md", rec["reason"])
        self.eventually(lambda: self.notes().count(ASKED) == 2)

    def test_resume_with_words_on_a_limit_sends_the_words(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": ""}}}))
        d = self.task("K-1")
        self.record(terminal="t1", task="T-001", task_dir=str(d), status="LIMIT", limit_until=time.time() + 3600,
                    reason="usage limit; resumes at 15:00")
        out = self.fleet("resume", "K-1", "--", "skip the flaky test")
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 skip the flaky test"]])
        self.assertEqual(out.strip().splitlines()[-1], NO_WATCHER)
        rec = tempo_fleet.load("K-1")
        self.assertIsNone(rec.get("limit_until"))
        self.assertNotEqual(rec["status"], "LIMIT")

    def live_hc(self, status="idle"):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": status, "turn": 4, "screen": ""}}}))

    def test_resume_on_a_running_worker_prints_sent(self):
        self.live_hc()
        d = self.task("K-1")
        self.record(terminal="t1", task="T-001", task_dir=str(d))
        out = self.fleet("resume", "K-1", "--", "use the new path")
        message = "/tempo:resume T-001 use the new path"
        self.assertEqual(self.hc()["sent"], [["t1", message]])
        lines = out.strip().splitlines()
        self.assertTrue(lines[0].startswith("K-1  RUNNING"), lines)
        self.assertEqual(lines[-2], f"SENT: K-1 {len(message)} chars to hc:t1")
        self.assertEqual(lines[-1], NO_WATCHER)

    def test_resume_not_sent_when_send_fails(self):
        self.live_hc(status="blocked")  # a dialog is open: hc refuses to type into it
        d = self.task("K-1")
        self.record(terminal="t1", task="T-001", task_dir=str(d))
        out = self.fleet("resume", "K-1", "--", "use the new path", code=1)
        self.assertIn("NOT SENT: K-1 the session shows a dialog", out)
        self.assertEqual(self.hc()["sent"], [])
        self.assertNotIn("SENT: K-1 ", out.replace("NOT SENT: K-1", ""))

    def test_resume_not_sent_when_no_live_session(self):
        self.record(backend="headless", status="WAITING", reason="waits", session_id=None)
        out = self.fleet("resume", "K-1", "--", "use the new path")
        self.assertIn("NOT SENT: K-1 no live session took the words; a new run starts with them", out)
        self.assertNotIn("\nSENT:", "\n" + out)

    def test_answer_on_a_running_worker_sends_the_words(self):
        self.live_hc()
        d = self.task("K-1")
        self.record(terminal="t1", task="T-001", task_dir=str(d))
        out = self.fleet("answer", "K-1", "--", "go with b")
        message = "/tempo:resume T-001 go with b"
        self.assertEqual(self.hc()["sent"], [["t1", message]])
        lines = out.strip().splitlines()
        self.assertEqual(lines[-2], f"SENT: K-1 {len(message)} chars to hc:t1")
        self.assertEqual(lines[-1], NO_WATCHER)
        self.fleet("answer", "K-1", "--", "and c")  # a second decision on a running worker goes in too
        self.assertEqual(len(self.hc()["sent"]), 2)
        self.record(key="K-2", backend="headless", terminal=None, status="RUNNING")
        out = self.fleet("answer", "K-2", "--", "go", code=1)
        self.assertIn("headless", out)
        self.assertEqual(len(self.hc()["sent"]), 2)

    def test_answer_on_a_waiting_worker_prints_sent_before_notify(self):
        self.live_hc(status="done")
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.record(terminal="t1", task="T-001", task_dir=str(d), status="WAITING", reason="waits")
        out = self.fleet("answer", "K-1", "--", "take a").strip().splitlines()
        self.assertTrue(out[-2].startswith("SENT: K-1 "), out)
        self.assertEqual(out[-1], NO_WATCHER)

    def test_answer_typed_but_supervisor_fails_is_not_reported_as_not_sent(self):
        self.live_hc(status="done")
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.record(terminal="t1", task="T-001", task_dir=str(d), status="WAITING", reason="waits")
        with mock.patch.object(tempo_fleet, "spawn_supervisor", side_effect=RuntimeError("the supervisor did not answer")):
            with self.assertRaises(SystemExit) as cm:
                tempo_fleet.cmd_answer(argparse.Namespace(key="K-1", text=["go"]))
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 go"]])  # the words did land
        self.assertEqual(cm.exception.code, "tempo_fleet: the supervisor did not answer")

    def test_answer_not_sent_when_send_fails(self):
        self.live_hc(status="blocked")
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.record(terminal="t1", task="T-001", task_dir=str(d), status="WAITING", reason="waits")
        out = self.fleet("answer", "K-1", "--", "go", code=1)
        self.assertTrue(out.startswith("NOT SENT: K-1 the session shows a dialog"), out)

    def test_status_row_drops_the_old_wait_text_after_an_answer(self):
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        st = tempo_fleet.task_state({"task_dir": str(d), "cwd": str(self.repo)})
        old = "GATE-PLAN: wait for you"
        st["next"] = old
        stamp = time.mktime(time.strptime("2026-01-02 09:41", "%Y-%m-%d %H:%M"))
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), status="RUNNING", reason=None,
                          answered=tempo_fleet.asked(st), answer="go", answer_at=stamp, answer_next=old)
        row = tempo_fleet.line_of(rec, st)  # typed in; state.json still shows the question
        self.assertTrue(row.endswith("answer sent 09:41"), row)
        self.assertNotIn("wait for", row)
        cleared = {**st, "status": "RUNNING", "waiting": None}  # the worker's resume ran `wait --clear`: next is kept
        self.assertTrue(tempo_fleet.line_of(rec, cleared).endswith("answer sent 09:41"))
        # a relaunch carries the answer: the old reason stays on the record until the launch clears it
        queued = {**rec, "status": "RELAUNCH", "reason": "TEMPO WAITING: old question"}
        row = tempo_fleet.line_of(queued, st)
        self.assertTrue(row.endswith("answer queued 09:41"), row)
        self.assertNotIn("old question", row)
        # the worker wrote its next state: shown as before
        moved = {**cleared, "next": "BUILD: step 2"}
        self.assertTrue(tempo_fleet.line_of(rec, moved).endswith("BUILD: step 2"))
        # a new question (another wait) and a reason set by stop_for_jorge show as before
        again = {**st, "wait_seq": 5, "next": "GATE-PLAN: new question"}
        self.assertTrue(tempo_fleet.line_of(rec, again).endswith("GATE-PLAN: new question"))
        waiting = {**rec, "status": "WAITING", "reason": "the new reason"}
        self.assertTrue(tempo_fleet.line_of(waiting, cleared).endswith("the new reason"))
        # the record ended: no answer text
        for end in ("DONE", "FAILED", "ABORTED"):
            self.assertTrue(tempo_fleet.line_of({**rec, "status": end}, st).endswith(old), end)
        # words given to a RUNNING worker that had no open question: its current next, never `answer sent`
        decision = {**rec, "answered": None, "answer_next": None}
        self.assertTrue(tempo_fleet.line_of(decision, {**cleared, "next": "BUILD: step 2"}).endswith("BUILD: step 2"))
        # no answer on the record: the old text, as before
        bare = {**rec, "answered": None, "answer_at": None, "answer_next": None}
        self.assertTrue(tempo_fleet.line_of(bare, st).endswith(old))

    def held_worker(self):
        """A worker whose answer went in (typed) while state.json still shows the answered question."""
        self.live_hc(status="done")
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), status="WAITING", reason="waits")
        tempo_fleet.wake(rec, "take a", by_you=True)
        return d

    def test_status_key_details_do_not_show_the_answered_question_as_open(self):
        d = self.held_worker()
        st = tempo_fleet.task_state(tempo_fleet.load("K-1"))
        out = self.fleet("status", "K-1")
        self.assertRegex(out, r"next: answer sent \d\d:\d\d, the worker has not picked it up yet")
        self.assertNotIn("TEMPO WAITING:", out)
        self.assertNotIn("wait for", out)
        self.assertIsNone(json.loads(self.fleet("status", "K-1", "--json"))["waiting_line"])
        # a reason set since (the worker stopped on a new question): the old lines
        tempo_fleet.update("K-1", status="WAITING", reason="TEMPO WAITING: a new one")
        out = self.fleet("status", "K-1")
        self.assertNotIn("has not picked it up yet", out)
        self.assertIn("TEMPO WAITING:", out)
        self.assertIsNotNone(json.loads(self.fleet("status", "K-1", "--json"))["waiting_line"])
        # a new wait_seq on the state: a new question
        tempo_fleet.update("K-1", status="RUNNING", reason=None)
        self.state("wait", d, "--clear")
        (d / "esc-2.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-2.md")
        out = self.fleet("status", "K-1")
        self.assertNotIn("has not picked it up yet", out)
        self.assertIn("TEMPO WAITING:", out)
        # a relaunch carries the answer
        tempo_fleet.update("K-1", status="RELAUNCH", reason="old")
        tempo_fleet.update("K-1", answered=tempo_fleet.asked(tempo_fleet.task_state(tempo_fleet.load("K-1"))),
                           answer_next=tempo_fleet.task_state(tempo_fleet.load("K-1")).get("next") or "")
        self.assertRegex(self.fleet("status", "K-1"), r"next: answer queued \d\d:\d\d, the worker has not picked it up yet")

    def test_answer_hold_text_is_one_rule_for_row_and_detail(self):
        self.held_worker()
        rec = tempo_fleet.load("K-1")
        st = tempo_fleet.task_state(rec)
        hold = tempo_fleet.answer_hold(rec, st)
        self.assertRegex(hold, r"^answer sent \d\d:\d\d$")
        self.assertTrue(tempo_fleet.line_of(rec, st).endswith(hold))
        self.assertIn(f"next: {hold}, the worker has not picked it up yet", self.fleet("status", "K-1"))
        self.assertIsNone(tempo_fleet.answer_hold({**rec, "status": "DONE"}, st))
        self.assertIsNone(tempo_fleet.answer_hold({**rec, "reason": "x"}, st))
        self.assertIsNone(tempo_fleet.answer_hold({**rec, "answered": None}, st))

    def test_wake_records_the_next_text_the_answer_went_in_with(self):
        self.live_hc(status="done")
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), status="WAITING", reason="waits")
        want = tempo_fleet.task_state(rec).get("next") or ""
        tempo_fleet.wake(rec, "take a", by_you=True)
        self.assertEqual(tempo_fleet.load("K-1")["answer_next"], want)
        tempo_fleet.wake(tempo_fleet.load("K-1"))  # a bare wake is no answer
        self.assertIsNone(tempo_fleet.load("K-1")["answer_next"])

    def test_a_later_decision_keeps_the_hold_and_a_first_one_sets_none(self):
        self.live_hc(status="done")
        d = self.task("K-1")
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), status="RUNNING")
        tempo_fleet.wake(rec, "use the new path", by_you=True)  # no open question, no hold: nothing to hold
        got = tempo_fleet.load("K-1")
        self.assertIsNone(got["answered"])
        self.assertIsNone(got["answer_next"])
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        tempo_fleet.wake(tempo_fleet.load("K-1"), "take a", by_you=True)  # answers the question: the hold is set
        held = tempo_fleet.load("K-1")
        self.assertTrue(held["answered"])
        self.state("wait", d, "--clear")  # the worker's resume cleared the wait; `next` stays
        tempo_fleet.wake(tempo_fleet.load("K-1"), "and also this", by_you=True)  # a new decision, no question open
        again = tempo_fleet.load("K-1")
        self.assertEqual((again["answered"], again["answer_next"]), (held["answered"], held["answer_next"]))
        self.assertEqual(again["answer"], "and also this")
        row = tempo_fleet.line_of(again)
        self.assertRegex(row, r"answer sent \d\d:\d\d$")

    def test_notify_line_can_be_switched_off(self):
        # start and resume run through the CLI (their supervisors only matter for the lines they print). The answer
        # runs in this process on its own worker with no supervisor started: a supervisor ticking on the WAITING
        # record would move it to STALLED (the fake session is done) before the answer ran.
        for value, shown in (("0", False), (None, True)):
            with self.subTest(value=value):
                key = "N-1" if shown else "N-0"
                if value is None:
                    self.env.pop("TEMPO_FLEET_NOTIFY_LINE", None)
                else:
                    self.env["TEMPO_FLEET_NOTIFY_LINE"] = value
                self.live_hc()
                self.record(key=key, terminal="t1", task=None, status="RUNNING")
                started = self.fleet("start", f"S-{key}", "--repo", self.repo, "--", "add a thing")
                resumed = self.fleet("resume", key, "--", "some words")
                self.live_hc(status="done")
                d = self.task(key, tid="T-" + key)
                (d / "esc-1.md").write_text("# Escalation\n")
                self.state("wait", d, "esc-1.md")
                akey = "A-" + key
                self.record(key=akey, terminal="t1", task="T-" + key, task_dir=str(d), status="WAITING", reason="waits",
                            run_id="run1")
                buf = io.StringIO()
                with mock.patch.object(tempo_fleet, "spawn_supervisor", return_value=None), \
                        mock.patch.dict(os.environ, {k: v for k, v in self.env.items()
                                                     if k in ("TEMPO_FLEET_NOTIFY_LINE",)}), \
                        contextlib.redirect_stdout(buf):
                    if value is None:
                        os.environ.pop("TEMPO_FLEET_NOTIFY_LINE", None)
                    tempo_fleet.cmd_answer(argparse.Namespace(key=akey, text=["take a"]))
                answered = buf.getvalue()
                self.assertIn("SENT: ", answered)
                for out in (started, resumed, answered):
                    self.assertEqual("NOTIFY:" in out, shown, out)
                    if shown:
                        self.assertTrue(out.strip().splitlines()[-1].startswith("NOTIFY:"), out)

    def test_two_keys_never_share_a_terminal_name(self):
        for impl, limit in ((tempo_fleet.Hc, 32), (tempo_fleet.Tmux, None)):
            names = [impl.term_name(k) for k in ("AV-1.2", "AV-1-2", "av-1-2", "ab", "AB", "A" * 30 + "-1",
                                                  "A" * 30 + "-2", "a.b", "a-b")]
            self.assertEqual(len(set(names)), len(names), (impl, names))
            for n in names:
                self.assertTrue(n.startswith("tempo-fleet-"))
                if limit:
                    self.assertLessEqual(len(n), limit)
                    self.assertRegex(n, r"^[a-z0-9_-]+$")
        self.assertEqual(tempo_fleet.Hc.term_name("av-1-2"), "tempo-fleet-av-1-2")
        self.assertEqual(tempo_fleet.Tmux.term_name("PD-8"), "tempo-fleet-PD-8")


class Screen(unittest.TestCase):
    def test_limit_lines_and_reset_times(self):
        self.assertEqual(tempo_fleet.screen_limit("all good\n> "), (False, None))
        # a task that talks about limits earlier on the screen is not a limit
        self.assertFalse(tempo_fleet.screen_limit("usage limit reached\n" + "\n".join(f"line {i}" for i in range(20)))[0])
        hit, at = tempo_fleet.screen_limit("x\nYou've hit your limit · resets 3:30pm (UTC)")
        self.assertTrue(hit)
        import datetime as dt
        got = dt.datetime.fromtimestamp(at, dt.timezone.utc)
        self.assertEqual((got.hour, got.minute), (15, 30))
        self.assertGreater(at, time.time())
        self.assertLess(at - time.time(), 86400 + 60)
        self.assertEqual(tempo_fleet.screen_limit("Claude usage limit reached."), (True, None))
        hit, at = tempo_fleet.screen_limit("Your limit will reset at 5pm")
        self.assertTrue(hit)
        self.assertEqual(dt.datetime.fromtimestamp(at).astimezone().hour, 17)

    def test_task_text_about_limits_and_resets_is_not_a_limit(self):
        for text in ("⏺ Done. The export now retries when the API rate limit resets (Retry-After).\n> ",
                     "⏺ CI-WAIT: watching PR 42. Spec D-2: per-user limit, counter resets at 0:00 UTC.\n> ",
                     "⏺ Spec §1 D-3: the upload limit reached; reset by admin\n> ",
                     "+ // when the limit is hit the window resets at 0\n> ",
                     "⏺ Usage limit reached handling: " + "the client backs off and retries later " * 4 + "\n> "):
            self.assertEqual(tempo_fleet.screen_limit(text), (False, None), text)

    def test_the_banner_counts_behind_the_ui_glyphs_and_its_reset_is_read_from_it(self):
        import datetime as dt
        hit, at = tempo_fleet.screen_limit("⏺ counter resets at 9am\n  ⎿  You\u2019ve hit your limit · resets 3pm (UTC)\n> ")
        self.assertTrue(hit)
        self.assertEqual(dt.datetime.fromtimestamp(at, dt.timezone.utc).hour, 15)  # not the 9am in the task text
        self.assertTrue(tempo_fleet.screen_limit("5-hour limit reached ∙ resets 3pm")[0])
        self.assertTrue(tempo_fleet.screen_limit("Weekly limit reached ∙ resets Oct 9, 10am")[0])
        self.assertTrue(tempo_fleet.screen_limit("You're out of extra usage · resets 4pm")[0])
        self.assertEqual(tempo_fleet.screen_limit("Claude AI usage limit reached|1700000000"), (True, None))


class RunLog(Base):
    def log(self, *events, offset_events=()):
        p = tempo_fleet.log_path("K-1", "jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        before = "".join(json.dumps(e) + "\n" for e in offset_events)
        p.write_text(before + "".join((e if isinstance(e, str) else json.dumps(e)) + "\n" for e in events))
        return {"key": "K-1", "log_offset": len(before.encode())}

    def test_the_run_summary_gives_turns_cost_denials_and_error(self):
        old = [{"type": "result", "num_turns": 50, "total_cost_usd": 9.0, "permission_denials": [{}, {}]}]
        rec = self.log({"type": "system"}, "not json", [1, 2],
                       {"type": "result", "is_error": True, "subtype": "error_during_execution", "result": "boom",
                        "num_turns": 3, "total_cost_usd": 0.5, "permission_denials": [{"tool_name": "Bash"}]},
                       offset_events=old)
        self.assertEqual(tempo_fleet.read_run_log(rec), {"limit": False, "resets_at": None, "usd": 0.5, "turns": 3,
                                                         "denied": 1, "error": "boom"})
        self.assertEqual(tempo_fleet.read_run_log({"key": "nope"})["turns"], 0)

    def test_rate_limit_events_are_kept_as_usage_readings(self):
        import tempo_usage
        rec = self.log({"type": "rate_limit_event", "rate_limit_info": {
                           "status": "allowed_warning", "resetsAt": 1900000000, "rateLimitType": "seven_day",
                           "utilization": 0.91}},
                       {"type": "rate_limit_event", "rate_limit_info": {
                           "status": "rejected", "resetsAt": 1800000000, "rateLimitType": "five_hour"}},
                       {"type": "result", "is_error": True, "result": "x"})
        self.assertTrue(tempo_fleet.read_run_log(rec)["limit"])
        got = tempo_usage.readings()
        self.assertEqual((got["five_hour"]["used_pct"], got["five_hour"]["resets_at"], got["five_hour"]["source"]),
                         (100.0, 1800000000.0, "stream"))
        self.assertEqual(got["seven_day"]["used_pct"], 91.0)

    def test_a_refused_run_is_a_limit_and_a_turn_or_cost_cap_is_not(self):
        rec = self.log({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 1}},
                       {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1700000000}},
                       {"type": "result", "is_error": True, "result": "x"})
        got = tempo_fleet.read_run_log(rec)
        self.assertEqual((got["limit"], got["resets_at"]), (True, 1700000000))
        rec = self.log({"type": "result", "is_error": True, "api_error_status": 429, "result": "x"})
        self.assertTrue(tempo_fleet.read_run_log(rec)["limit"])
        rec = self.log({"type": "result", "is_error": True, "result": "You've hit your limit · resets 3pm"})
        self.assertTrue(tempo_fleet.read_run_log(rec)["limit"])
        rec = self.log({"type": "result", "is_error": True, "subtype": "error_max_turns",
                        "result": "Reached the max turns limit"})
        got = tempo_fleet.read_run_log(rec)
        self.assertFalse(got["limit"])
        self.assertEqual(got["error"], "Reached the max turns limit")
        rec = self.log({"type": "result", "is_error": True, "subtype": "error_max_budget_usd"})
        self.assertEqual(tempo_fleet.read_run_log(rec)["error"], "error_max_budget_usd")


class Headless(Base):
    def setUp(self):
        super().setUp()
        put(self.fake / "hc.json", json.dumps({"next": 1, "terms": {}, "sent": [], "down": True}))
        put(self.fake / "tmux.json", json.dumps({"sessions": {}, "sent": [], "absent": True}))

    def scenarios(self, *kinds):
        (self.fake / "claude-scenarios.json").write_text(json.dumps(list(kinds)))

    def test_a_headless_run_starts_no_notifier_and_no_banner(self):
        # Base runs with TEMPO_NOTIFY=0: a fake worker that waits and ends, and the supervisor's own tells, leave no
        # notifier process and no osascript or notify-send call, neither the recording stubs' nor the guard's
        self.scenarios("waiting")
        self.fleet("start", "PD-9", "--repo", self.repo, "--", "add a thing")
        self.until("PD-9", {"WAITING"})
        time.sleep(0.5)
        ps = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True).stdout
        self.assertEqual([x for x in ps.splitlines() if "tempo_notify" in x and str(self.tmp) in x], [])
        self.assertEqual(self.notes(), "")
        self.assertFalse((self.tmp / "guard.txt").exists())

    def test_a_usage_limit_waits_for_the_reset_then_resumes_and_finishes(self):
        self.scenarios("limit", "done")
        self.fleet("start", "PD-3", "--repo", self.repo, "--", "add a thing")
        rec = self.until("PD-3", {"DONE"})
        self.eventually(lambda: tempo_state.records("ledger"))
        calls = self.calls()
        self.assertEqual([c["kind"] for c in calls], ["limit", "done"])
        self.assertEqual(calls[0]["msg"], "/tempo:feature --auto --no-explain add a thing")
        self.assertEqual(calls[1]["msg"], "/tempo:feature --auto --no-explain add a thing")  # no task yet: the first message again
        self.assertEqual(calls[0]["env"], {"TEMPO_FLEET": "PD-3", "TEMPO_FLEET_CI": "detach",
                                           "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0",
                                           "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "CLAUDE_CODE_DISABLE_ADVISOR_TOOL": "1"})
        self.assertEqual((rec["limits_hit"], rec["backend"], rec["task"]), (1, "headless", "T-001"))
        cells = list(tempo_state.records("ledger")["1"].values())
        self.assertEqual((cells[6], cells[7], cells[9], cells[10], cells[11], cells[12]),
                         ("headless", "DONE", "6", "1.35", "1", "1"))  # turns, USD of both runs, one limit, one denial
        self.eventually(lambda: tempo_fleet.load("PD-3")["supervisor_pid"] is None)  # it ended on purpose: not an orphan

    def test_a_question_ends_the_run_and_the_answer_starts_a_new_one(self):
        self.scenarios("waiting", "resume-done")
        self.fleet("start", "PD-4", "--repo", self.repo, "--", "add a thing")
        out = self.fleet("status", "--wait", "PD-4")
        self.assertIn("PD-4  WAITING  T-001", out)
        self.assertIn("TEMPO WAITING: T-001", out)
        self.assertNotIn("ORPHANED", self.fleet("status"))
        self.fleet("answer", "PD-4", "--", "go", "--with", "a")
        self.until("PD-4", {"DONE"})
        self.assertEqual(self.calls()[1]["msg"], "/tempo:resume T-001 go --with a")

    def test_a_run_that_ends_without_a_word_fails_and_resume_relaunches_it(self):
        self.notifier_on()
        self.scenarios("error", "done")
        self.fleet("start", "PD-5", "--repo", self.repo, "--", "add a thing")
        rec = self.until("PD-5", {"FAILED"})
        self.assertIn("boom", rec["reason"])
        self.eventually(lambda: "run ended with no task folder" in self.notes())
        self.fleet("resume", "PD-5")
        self.until("PD-5", {"DONE"})

    def test_ci_wait_detaches_and_the_fleet_resumes_the_worker_with_the_verdict(self):
        self.scenarios("ci", "resume-done")
        self.fleet("start", "PD-6", "--repo", self.repo, "--", "add a thing")
        self.until("PD-6", {"DONE"}, timeout=60)
        msg = self.calls()[1]["msg"]
        self.assertTrue(msg.startswith("/tempo:resume T-001 ci-verdict: "), msg)
        self.assertIn("MERGED: https://github.com/o/r/pull/7", msg)


    def test_ci_wait_watches_every_open_pr_with_its_own_checkout_and_files(self):
        # orchestrator 3.12.1 step 0: one watch per OPEN PR, the main PR's files in ci/, every other PR's in ci/<KEY>/
        fake_ci = self.tmp / "fake_ci.py"
        fake_ci.write_text(
            "import json, os, sys, time\n"
            "a = sys.argv[1:]\n"
            "open(os.path.join(os.environ['FAKE'], 'ci-calls.jsonl'), 'a').write(json.dumps(a) + '\\n')\n"
            "if a[a.index('--pr') + 1] == '3':\n"
            "    print('RED: lint failed'); sys.exit(0)\n"
            "time.sleep(60); print('TIMEOUT: pending')\n")
        lib = self.tmp / "lib"
        lib.mkdir()
        d = self.task("K-1")
        self.state("pr", d, "add", "https://github.com/o/lib/pull/3", "--checkout", lib)
        self.state("pr", d, "add", "https://github.com/o/lib/pull/4", "--checkout", lib)
        self.state("pr", d, "merged", "https://github.com/o/lib/pull/4")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        st = tempo_state.read(d)
        st["prs"].reverse()  # the main PR need not come first (a list another writer ordered)
        self.assertNotEqual(st["prs"][0]["url"], "https://github.com/o/r/pull/7")
        (d / "ci" / "o-lib-3").mkdir(parents=True)
        (d / "ci" / "o-lib-3" / "rules.json").write_text('{"ignored_checks": ["web"]}')
        self.assertEqual(tempo_fleet.ignored_checks(st, d), {"https://github.com/o/r/pull/7": [], "https://github.com/o/lib/pull/3": ["web"]})
        rec = self.record(backend="headless", status="CI-WAIT", task_dir=str(d), runs=[{"start": 1, "end": 2}])
        woken = []
        with mock.patch.object(tempo_fleet, "CI_PY", fake_ci), \
                mock.patch.object(tempo_fleet, "wake", lambda r, words=None, only_from=None: woken.append(words)):
            started = time.time()
            self.assertEqual(tempo_fleet.ci_step(rec, st), 0)
        self.assertLess(time.time() - started, 30)  # the main PR's watch was stopped, not waited out
        self.assertEqual(woken, ["ci-verdict: PR https://github.com/o/lib/pull/3: RED: lint failed"])
        calls = {c[c.index("--pr") + 1]: c for c in
                 (json.loads(x) for x in (self.fake / "ci-calls.jsonl").read_text().splitlines())}
        self.assertEqual(sorted(calls), ["3", "7"])  # the merged PR 4 is not watched
        flag = lambda c, f: c[c.index(f) + 1]
        self.assertEqual(flag(calls["7"], "--repo"), str(self.repo))
        self.assertEqual(flag(calls["7"], "--ack"), str(d / "ci" / "reviews-read.txt"))
        self.assertEqual(flag(calls["7"], "--known-red"), str(d / "ci" / "known-red.txt"))
        self.assertEqual(flag(calls["3"], "--repo"), str(lib))
        self.assertEqual(flag(calls["3"], "--ack"), str(d / "ci" / "o-lib-3" / "reviews-read.txt"))
        self.assertEqual(flag(calls["3"], "--known-red"), str(d / "ci" / "o-lib-3" / "known-red.txt"))
        self.assertEqual(flag(calls["3"], "--rules"), str(d / "ci" / "o-lib-3" / "rules.json"))
        self.assertNotIn("--rules", calls["7"])  # the worker wrote none for that PR

    def slow_red_ci(self, delay):
        fake_ci = self.tmp / "slow_ci.py"
        fake_ci.write_text(f"import time\ntime.sleep({delay}); print('RED: lint failed')\n")
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        st = tempo_state.read(d)
        rec = self.record(backend="headless", status="CI-WAIT", task="T-001", task_dir=str(d),
                          runs=[{"start": 1, "end": 2}])
        return fake_ci, rec, st

    def test_words_given_at_ci_wait_stop_the_watch_and_are_never_replaced_by_its_verdict(self):
        fake_ci, rec, st = self.slow_red_ci(3)
        t = threading.Timer(0.5, lambda: tempo_fleet.wake(tempo_fleet.load("K-1"), "use the staging DB"))
        t.start()
        with mock.patch.object(tempo_fleet, "CI_PY", fake_ci):
            started = time.time()
            self.assertEqual(tempo_fleet.ci_step(rec, st), 0)
        t.join()
        self.assertLess(time.time() - started, 2.5)  # the watch stopped for the resume, no verdict waited for
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["pending"]), ("RELAUNCH", "/tempo:resume T-001 use the staging DB"))

    def test_a_verdict_that_comes_after_your_words_does_not_replace_them(self):
        fake_ci, rec, st = self.slow_red_ci(0)
        tempo_fleet.wake(rec, "use the staging DB")  # recorded between the watch's last look and its verdict
        tempo_fleet.wake(rec, "ci-verdict: RED: lint failed", only_from={"CI-WAIT"})
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["pending"], "/tempo:resume T-001 use the staging DB")
        tempo_fleet.update("K-1", status="CI-WAIT", pending=None)
        tempo_fleet.wake(rec, "ci-verdict: RED: lint failed", only_from={"CI-WAIT"})
        self.assertEqual(tempo_fleet.load("K-1")["pending"], "/tempo:resume T-001 ci-verdict: RED: lint failed")

    def test_resume_with_words_never_starts_a_second_headless_run_or_replaces_pending_words(self):
        d = self.task("K-1")
        for status in ("RUNNING", "STARTING"):
            self.record(backend="headless", status=status, task="T-001", task_dir=str(d), pid=None,
                        runs=[{"start": time.time()}])
            out = self.fleet("resume", "K-1", "--", "also add a test", code=1)
            self.assertIn("takes no input while it runs" if status == "RUNNING" else "is starting a new run", out)
            rec = tempo_fleet.load("K-1")
            self.assertEqual((rec["status"], rec.get("pending")), (status, None))
        self.record(backend="headless", status="RELAUNCH", task="T-001", task_dir=str(d),
                    pending="/tempo:resume T-001 take a")
        self.assertIn("starting a new run with: /tempo:resume T-001 take a",
                      self.fleet("resume", "K-1", "--", "also add a test", code=1))
        self.assertEqual(tempo_fleet.load("K-1")["pending"], "/tempo:resume T-001 take a")
        self.assertEqual(self.calls(), [])

    def test_a_finished_run_is_read_once_so_denials_are_not_counted_twice(self):
        p = tempo_fleet.log_path("K-1", "jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"type": "result", "num_turns": 3, "permission_denials": [{"tool_name": "Bash"}]}) + "\n")
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        rec = self.record(backend="headless", status="RUNNING", runs=[{"start": time.time() - 60}], log_offset=0,
                          pid=None)
        self.assertEqual(tempo_fleet.tick(rec), 0)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["denied"]), ("CI-WAIT", 1))
        # the worker now waits on you at CI-WAIT: the next ticks see the same ended run and read nothing again
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        tempo_fleet.tick(rec)
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["denied"], rec["runs"][0]["turns"]), ("WAITING", 1, 3))


    def waiting_task(self):
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation: COSTLY\n")
        self.state("wait", d, "esc-1.md")
        return d

    def test_a_question_outranks_a_usage_limit_and_a_waiting_task_is_never_resumed_bare(self):
        """A run that stopped for you (say at a COSTLY stop) and then met a usage limit waits for your answer; a bare
        resume after the reset would take the COSTLY recommendations as your answer."""
        self.notifier_on()
        p = tempo_fleet.log_path("K-1", "jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"type": "result", "is_error": True, "api_error_status": 429,
                                 "result": "You've hit your usage limit · resets 5pm"}) + "\n")
        d = self.waiting_task()
        rec = self.record(backend="headless", status="RUNNING", runs=[{"start": time.time() - 60}], log_offset=0,
                          pid=None, task="T-001", task_dir=str(d))
        self.assertIsNone(tempo_fleet.tick(rec))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIn("esc-1.md", rec["reason"])
        self.assertIn(ASKED, self.notes())
        # a limit recorded before the question showed (or by an older fleet) still never ends in a bare resume
        tempo_fleet.update("K-1", status="LIMIT", limit_until=time.time() - 1)
        self.assertIsNone(tempo_fleet.tick(tempo_fleet.load("K-1")))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIsNone(rec.get("pending"))
        self.assertEqual(self.calls(), [])

    def test_an_answer_cut_short_by_a_usage_limit_is_sent_again_after_the_reset(self):
        d = self.waiting_task()
        rec = self.record(backend="headless", status="WAITING", runs=[{"start": time.time() - 60, "end": time.time()}],
                          task="T-001", task_dir=str(d))
        rec = tempo_fleet.wake(rec, "take a")  # your answer; its run then hits the limit before clearing the wait
        tempo_fleet.update("K-1", status="LIMIT", limit_until=time.time() - 1, pending=None)
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "RELAUNCH")
        self.assertEqual(rec["pending"], "/tempo:resume T-001 take a")

    def test_a_resumed_stopped_task_whose_run_meets_a_limit_waits_it_out_and_keeps_your_words(self):
        """The task keeps ABORTED until the resumed run's resume writes the state: a run the account refused before
        that is a usage limit, not the task's end, and the words go again after the reset."""
        self.scenarios("waiting", "limit", "resume-done")
        self.fleet("start", "PD-1", "--repo", self.repo, "--", "add a thing")
        self.until("PD-1", {"WAITING"})
        self.fleet("stop", "PD-1")
        time.sleep(0.05)
        self.fleet("resume", "PD-1", "--", "take", "b")
        rec = self.until("PD-1", {"DONE"})
        self.assertEqual([c["kind"] for c in self.calls()], ["waiting", "limit", "resume-done"])
        self.assertEqual([c["msg"] for c in self.calls()[1:]], ["/tempo:resume T-001 take b"] * 2)
        self.assertEqual(rec["limits_hit"], 1)
        self.eventually(lambda: [r["status"] for r in tempo_state.records("ledger").values()].count("ABORTED") == 1)

    def test_a_resumed_done_task_whose_run_writes_nothing_is_done(self):
        d = self.task("K-1")
        self.state("set", d, "--pr", "https://github.com/o/r/pull/7")
        self.state("set", d, "--stage", "DONE")
        state_seed.set_written(d, time.time() - 60)
        rec = self.record(backend="headless", status="RUNNING", task="T-001", task_dir=str(d), pid=None,
                          runs=[{"start": time.time() - 5}], resumed_from="DONE", resumed_at=time.time() - 10)
        self.assertIsNone(tempo_fleet.tick(rec))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "DONE")

    def test_a_green_pr_watched_at_ci_wait_takes_a_bare_resume(self):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7",
                   "--next", "CI-WAIT: green, waiting on merge")
        (d / "pr.md").write_text("# PR\n")
        self.state("wait", d, "pr.md")
        rec = self.record(backend="headless", status="RUNNING", task="T-001", task_dir=str(d),
                          runs=[{"start": 1, "end": 2}], pid=None)
        tempo_fleet.tick(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "CI-WAIT")
        self.assertIn("the fleet watches it", rec["reason"])
        self.assertIn("`resume K-1` picks it up", rec["reason"])
        with mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.cmd_resume(mock.Mock(key="K-1", words=[]))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["pending"]), ("RELAUNCH", "/tempo:resume T-001"))
        # a headless worker at its CI watch (no wait on you) still has nothing to resume
        self.state("wait", d, "--clear")
        self.state("set", d, "--next", "CI-WAIT: watch PR 7")
        tempo_fleet.update("K-1", status="CI-WAIT")
        self.assertIn("nothing to resume", self.fleet("resume", "K-1", code=1))


class Queue(Base):
    def test_past_the_cap_a_worker_queues_with_its_reason_and_starts_when_a_slot_frees(self):
        self.config("limits:\n  max_parallel_tasks: 1\n")
        self.fleet("start", "A-1", "--repo", self.repo, "--", "first")
        out = self.fleet("start", "B-2", "--repo", self.repo, "--", "second")
        self.assertIn("B-2  QUEUED", out)
        self.assertIn("slot: 1 of 1 tasks running (A-1)", out)
        self.assertEqual(len(self.hc()["terms"]), 1)
        d = self.task("A-1")
        self.state("set", d, "--stage", "DONE")
        self.until("A-1", {"DONE"})
        self.until("B-2", {"RUNNING"})
        self.assertEqual(self.hc()["terms"]["t2"]["labels"]["tempo-fleet"], "B-2")

    def test_after_waits_for_the_dependency_pr_and_fails_when_it_fails(self):
        self.fleet("start", "A-1", "--repo", self.repo, "--", "first")
        out = self.fleet("start", "C-3", "--repo", self.repo, "--after", "A-1", "--", "third")
        self.assertIn("C-3  QUEUED", out)
        self.assertIn("after A-1", out)
        d = self.task("A-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/1", "--next", "CI-WAIT: watch PR 1")
        self.until("C-3", {"RUNNING"})
        argv = self.hc()["terms"]["t2"]["argv"]
        self.assertTrue(any("It comes after fleet task A-1 (https://github.com/o/r/pull/1)" in x for x in argv), argv)
        self.fleet("start", "D-4", "--repo", self.repo, "--after", "C-3", "--", "fourth")
        self.fleet("stop", "C-3")
        rec = self.until("D-4", {"FAILED"})
        self.assertIn("dependency: C-3 ended ABORTED", rec["reason"])

    def test_an_orphaned_worker_whose_session_lives_keeps_its_slot(self):
        # #223: three workers fill the cap (3), their supervisors die, their sessions keep running
        terms = {f"t{i}": {"address": f"t{i}", "labels": {"tempo-fleet": f"K-{i}", "tempo-fleet-run": "run1"},
                           "state": "live", "status": "working", "turn": 2, "screen": ""} for i in (1, 2, 3)}
        put(self.fake / "hc.json", json.dumps({"next": 4, "sent": [], "terms": terms}))
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        for i in (1, 2, 3):
            self.record(key=f"K-{i}", terminal=f"t{i}", supervisor_pid=dead.pid)
        self.assertTrue(all(tempo_fleet.orphaned(tempo_fleet.load(f"K-{i}")) for i in (1, 2, 3)))
        q = self.record(key="Q-1", status="QUEUED")
        why = tempo_fleet.slot_wait(q)
        self.assertIsNotNone(why, "a 4th worker got a slot while 3 orphaned workers' sessions still run (cap 3)")
        self.assertIn("slot: 3 of 3 tasks running", why)

    def orphans(self, n=3, hc=None):
        terms = {f"t{i}": {"address": f"t{i}", "labels": {"tempo-fleet": f"K-{i}", "tempo-fleet-run": "run1"},
                           "state": "live", "status": "working", "turn": 2, "screen": ""} for i in range(1, n + 1)}
        put(self.fake / "hc.json", json.dumps({"next": n + 1, "sent": [], "terms": terms, **(hc or {})}))
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        for i in range(1, n + 1):
            self.record(key=f"K-{i}", terminal=f"t{i}", supervisor_pid=dead.pid)

    def test_an_orphaned_worker_whose_session_ended_frees_its_slot(self):
        self.orphans()
        h = self.hc()
        del h["terms"]["t1"]
        put(self.fake / "hc.json", json.dumps(h))
        self.assertFalse(tempo_fleet.worker_alive(tempo_fleet.load("K-1")))
        self.assertTrue(tempo_fleet.worker_alive(tempo_fleet.load("K-2")))
        self.assertIsNone(tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")))

    def test_an_orphaned_worker_whose_terminal_is_another_runs_frees_its_slot(self):
        self.orphans()
        h = self.hc()
        h["terms"]["t1"]["labels"]["tempo-fleet-run"] = "run0"
        put(self.fake / "hc.json", json.dumps(h))
        self.assertFalse(tempo_fleet.worker_alive(tempo_fleet.load("K-1")))
        self.assertIsNone(tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")))

    def test_an_orphaned_worker_that_cannot_be_probed_keeps_its_slot(self):
        for fault in ("flaky", "down"):
            with self.subTest(fault):
                self.orphans(hc={fault: True})
                self.assertTrue(tempo_fleet.worker_alive(tempo_fleet.load("K-1")))
                why = tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED"))
                self.assertIsNotNone(why)
                self.assertIn("slot: 3 of 3 tasks running", why)

    def test_an_orphaned_record_with_no_terminal_has_no_worker_and_frees_its_slot(self):
        # its supervisor died after it took a slot (STARTING) and before the launch stored a terminal
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        for i, backend in enumerate(("hc", "tmux"), 1):
            self.record(key=f"N-{i}", backend=backend, status="STARTING", supervisor_pid=dead.pid)
            self.assertTrue(tempo_fleet.orphaned(tempo_fleet.load(f"N-{i}")))
            self.assertFalse(tempo_fleet.worker_alive(tempo_fleet.load(f"N-{i}")), backend)
        self.assertIsNone(tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED", fleet={
            **tempo_fleet.DEFAULTS, "limit_wait_minutes": 0}, cap=2)))

    def test_an_orphaned_worker_whose_terminal_exited_frees_its_slot(self):
        # F-3: hc still lists the terminal, but its process ended (Hc.probe reads that as the session's end)
        for state in ("exited", "finished"):
            with self.subTest(state):
                self.orphans()
                h = self.hc()
                h["terms"]["t1"]["state"] = state
                put(self.fake / "hc.json", json.dumps(h))
                self.assertFalse(tempo_fleet.worker_alive(tempo_fleet.load("K-1")))
                self.assertTrue(tempo_fleet.worker_alive(tempo_fleet.load("K-2")))
                self.assertIsNone(tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")))

    def tmux_orphans(self, live):
        sess = {f"tempo-fleet-K-{i}": {"cwd": str(self.repo), "argv": [], "screen": "",
                                       "opts": {"@tempo-fleet": f"K-{i}", "@tempo-fleet-run": "run1"}}
                for i in (1, 2, 3) if i in live}
        put(self.fake / "tmux.json", json.dumps({"sessions": sess, "sent": [], "absent": False}))
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        for i in (1, 2, 3):
            self.record(key=f"K-{i}", backend="tmux", terminal=f"tempo-fleet-K-{i}", supervisor_pid=dead.pid)

    def test_an_orphaned_tmux_worker_whose_session_is_gone_frees_its_slot(self):
        self.tmux_orphans(live=(2, 3))
        self.assertFalse(tempo_fleet.worker_alive(tempo_fleet.load("K-1")))
        self.assertTrue(tempo_fleet.worker_alive(tempo_fleet.load("K-2")))
        self.assertIsNone(tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")))

    def test_an_orphaned_tmux_worker_whose_session_lives_keeps_its_slot(self):
        self.tmux_orphans(live=(1, 2, 3))
        self.assertIn("slot: 3 of 3 tasks running", tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")))

    def test_the_slot_reason_names_the_orphaned_workers(self):
        self.orphans()
        self.assertEqual(tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")),
                         "slot: 3 of 3 tasks running (K-1, K-2, K-3), repo limit")

    def test_an_orphaned_relaunch_record_keeps_its_slot_whatever_its_terminal_does(self):
        # a RELAUNCH worker comes back by design (its old session may be gone): it still fills the cap
        self.orphans()
        put(self.fake / "hc.json", json.dumps({"next": 4, "sent": [], "terms": {}}))
        for i in (1, 2, 3):
            self.record(key=f"K-{i}", terminal=f"t{i}", status="RELAUNCH", supervisor_pid=tempo_fleet.load("K-1")["supervisor_pid"])
        self.assertIn("slot: 3 of 3 tasks running", tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")))
        # a RUNNING one whose terminal is gone frees it (the same setup, stored RUNNING)
        for i in (1, 2, 3):
            self.record(key=f"K-{i}", terminal=f"t{i}", status="RUNNING", supervisor_pid=tempo_fleet.load("K-1")["supervisor_pid"])
        self.assertIsNone(tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED")))

    def faulty(self, match, code, out=""):
        """tempo_fleet.run, except that a command `match` accepts answers with exit `code` and `out` (127: a timeout)."""
        real = tempo_fleet.run

        def run(cmd, *a, **k):
            if match(cmd):
                return subprocess.CompletedProcess(cmd, code, out, "")
            return real(cmd, *a, **k)
        return mock.patch.object(tempo_fleet, "run", run)

    def three_workers(self, backend):
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        if backend == "hc":
            self.orphans()
        elif backend == "tmux":
            self.tmux_orphans(live=(1, 2, 3))
        else:
            for i in (1, 2, 3):
                self.record(key=f"K-{i}", backend="headless", pid=os.getpid(), terminal=str(os.getpid()),
                            session_id="sid", supervisor_pid=dead.pid)

    def test_a_probe_that_could_not_ask_reads_the_worker_as_alive_and_one_that_answered_as_ended(self):
        # F-2: run() turns a timeout or OSError into exit 127; only a positive answer frees a slot
        is_ = lambda *w: (lambda cmd: list(cmd[:len(w)]) == list(w))  # noqa: E731
        cases = [  # (name, backend, command matched, exit, output, worker alive)
            ("hc garbled reply", "hc", is_("hc", "get"), 0, "not json", True),
            ("hc reply that is no object", "hc", is_("hc", "get"), 0, "[1]", True),
            ("hc timeout", "hc", is_("hc", "get"), 127, "", True),
            ("hc terminal not_found", "hc", is_("hc", "get"), 1, '{"error": "not_found"}', False),
            ("tmux has-session timeout", "tmux", is_("tmux", "has-session"), 127, "", True),
            ("tmux show-options timeout", "tmux", is_("tmux", "show-options"), 127, "", True),
            ("tmux has-session says no session", "tmux", is_("tmux", "has-session"), 1, "", False),
            ("headless ps timeout", "headless", is_("ps"), 127, "", True),
            ("headless ps answers nothing", "headless", is_("ps"), 0, "", True),
            ("headless ps shows another process", "headless", is_("ps"), 0, "vim notes.txt\n", False),
            ("headless ps says no such pid", "headless", is_("ps"), 1, "", False),
        ]
        for name, backend, match, code, out, alive in cases:
            with self.subTest(name):
                self.three_workers(backend)
                with self.faulty(match, code, out):
                    self.assertIs(tempo_fleet.worker_alive(tempo_fleet.load("K-1")), alive)
                    why = tempo_fleet.slot_wait(self.record(key="Q-1", status="QUEUED"))
                if alive:
                    self.assertIn("slot: 3 of 3 tasks running", why)
                else:
                    self.assertIsNone(why)

    def test_the_default_tmux_probe_still_reads_a_failed_has_session_as_gone(self):
        # the supervisor, wake, send, end and stop read it as before: only worker_alive asks strictly
        self.tmux_orphans(live=(1, 2, 3))
        rec = tempo_fleet.load("K-1")
        with self.faulty(lambda c: c[:2] == ["tmux", "has-session"], 127):
            self.assertIsNone(tempo_fleet.Tmux().info(rec))
            with self.assertRaises(tempo_fleet.Unreachable):
                tempo_fleet.Tmux().info(rec, strict=True)

    def test_a_headless_worker_is_alive_while_its_pid_runs_its_session(self):
        mine = self.record(key="H-1", backend="headless", pid=os.getpid(), session_id="sid")
        with mock.patch.object(tempo_fleet.Headless, "ours", staticmethod(lambda r, **kw: True)):
            self.assertTrue(tempo_fleet.worker_alive(mine))
        with mock.patch.object(tempo_fleet.Headless, "ours", staticmethod(lambda r, **kw: False)):
            self.assertFalse(tempo_fleet.worker_alive(mine))

    def test_status_json_tells_an_orphaned_record_whether_its_worker_lives(self):
        self.orphans(n=2)
        h = self.hc()
        del h["terms"]["t2"]
        put(self.fake / "hc.json", json.dumps(h))
        self.record(key="R-1", status="DONE")  # ended: not orphaned
        got = {r["key"]: r for r in json.loads(self.fleet("status", "--json"))}
        self.assertIs(got["K-1"]["worker_alive"], True)
        self.assertIs(got["K-2"]["worker_alive"], False)
        one = json.loads(self.fleet("status", "K-2", "--json"))
        self.assertIs(one["worker_alive"], False)
        self.assertIs(json.loads(self.fleet("status", "K-1", "--json"))["worker_alive"], True)
        self.assertNotIn("worker_alive", got["R-1"])

    def parked(self, key="K-1", **fields):
        """A headless worker stopped WAITING, no supervisor, its last run ended, its task DROPPED."""
        d = self.task(key, tid=f"T-{key}")
        st = tempo_state.read(d)
        st.update(status="DROPPED", dropped={"why": "done elsewhere"})
        state_seed.seed_task(d.parent, d.name, st)
        rec = self.record(key=key, backend="headless", status="WAITING", reason="a question", task=d.name, task_dir=str(d),
                          **{"supervisor_pid": None, "runs": [{"start": time.time() - 9, "end": time.time() - 5}], **fields})
        return d, rec

    def status(self, key=None, as_json=False):
        out = io.StringIO()
        a = argparse.Namespace(key=key, json=as_json, watch=False, wait=False, max=None)
        with mock.patch.object(sys, "stdout", out):
            tempo_fleet.cmd_status(a)
        return out.getvalue()

    def test_parked_worker_of_dropped_task_ends_aborted(self):
        self.parked("K-1")
        with mock.patch.object(tempo_fleet, "finish", wraps=tempo_fleet.finish) as fin:
            out = self.status()
            rec = tempo_fleet.load("K-1")
            self.assertEqual(rec["status"], "ABORTED")
            self.assertEqual(rec["reason"], "dropped: done elsewhere")
            self.assertTrue(rec["ended"])
            self.assertNotIn("WAITING", out)
            self.assertEqual(fin.call_count, 1)
            self.status()
            self.status("K-1", as_json=True)
            self.status(as_json=True)
            self.assertEqual(fin.call_count, 1)  # settled once
        self.parked("K-2")
        data = json.loads(self.status("K-2", as_json=True))
        self.assertEqual((data["status"], data["reason"]), ("ABORTED", "dropped: done elsewhere"))
        self.parked("K-3")
        self.assertEqual({r["key"]: r["status"] for r in json.loads(self.status(as_json=True))}["K-3"], "ABORTED")
        self.parked("K-4")
        lines, _ = tempo_fleet.watch_step({}, 0)
        self.assertEqual(tempo_fleet.load("K-4")["status"], "ABORTED")
        self.assertFalse([l for l in lines if "K-4" in l and "WAITING" in l])

    def test_parked_worker_left_alone_when_the_task_was_resumed_or_a_supervisor_lives(self):
        d, rec = self.parked("R-1", resumed_from="DROPPED", resumed_at=time.time() + 60)
        state_seed.set_written(d, time.time() - 60)
        self.parked("L-1", supervisor_pid=os.getpid())
        with mock.patch.object(tempo_fleet, "sup_alive", side_effect=lambda r: r["key"] == "L-1"), \
                mock.patch.object(tempo_fleet, "finish") as fin:
            self.status()
            fin.assert_not_called()
        self.assertEqual(tempo_fleet.load("R-1")["status"], "WAITING")
        self.assertEqual(tempo_fleet.load("L-1")["status"], "WAITING")
        self.parked("S-1")
        tempo_fleet.update("S-1", status="STARTING")
        with mock.patch.object(tempo_fleet, "sup_alive", side_effect=lambda r: r["key"] == "L-1"), \
                mock.patch.object(tempo_fleet, "finish") as fin:
            self.status()
            fin.assert_not_called()

    def test_after_dropped_dependency_fails(self):
        self.parked("K-1")
        self.record(key="J-1", status="QUEUED", after=["K-1"], runs=[])
        with mock.patch.object(tempo_fleet, "launch") as launch:
            tempo_fleet.queue_step(tempo_fleet.load("J-1"))
            launch.assert_not_called()
        self.assertEqual(tempo_fleet.load("K-1")["status"], "ABORTED")
        j = tempo_fleet.load("J-1")
        self.assertEqual(j["status"], "FAILED")
        self.assertEqual(j["reason"], "dependency: K-1 ended ABORTED")

    def test_after_a_dependency_whose_task_is_dropped_fails_before_the_fleet_settles_it(self):
        self.parked("K-1", supervisor_pid=os.getpid())
        with mock.patch.object(tempo_fleet, "sup_alive", return_value=True):
            ready, failed, why = tempo_fleet.dep_state("K-1")
        self.assertEqual((ready, failed, why), (False, True, "K-1 ended ABORTED"))

    def ledger_rows(self, key):
        return [l for l in self.ledger_lines() if f"\t{key}\t" in l]

    def test_settle_dropped_claims_once(self):
        old = self.parked("K-1")[1]  # the record as a second reader loaded it, before any call
        with mock.patch.object(tempo_fleet, "tell") as tell:
            first = tempo_fleet.settle_dropped(old)
            second = tempo_fleet.settle_dropped(old)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["reason"]), ("ABORTED", "dropped: done elsewhere"))
        self.assertTrue(rec["ended"])
        self.assertEqual(first["status"], "ABORTED")
        self.assertEqual(second["status"], "ABORTED")
        self.assertEqual(len(self.ledger_rows("K-1")), 1)
        self.assertEqual(tell.call_count, 1)

    def test_settle_dropped_settles_a_record_without_task_dir(self):
        d_n = self.parked("N-1")[0]
        tempo_fleet.update("N-1", task_dir=None, task=None)
        d_w = self.parked("W-1")[0]
        tempo_fleet.update("W-1", task_dir=None, task=None)
        st = tempo_state.read(d_w)
        st.pop("dropped")
        st["status"] = "WAITING-ON-JORGE"
        state_seed.seed_task(d_w.parent, d_w.name, st)
        try:
            r = subprocess.run([PY, str(SCRIPTS / "tempo_fleet.py"), "status"], capture_output=True, text=True,
                               env={**self.env, "TEMPO_FLEET_NOTIFY": "0"}, timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("tempo_fleet.py status hung: settle_dropped blocked on its own lock")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        n = tempo_fleet.load("N-1")
        self.assertEqual((n["status"], n["reason"], n["task_dir"]), ("ABORTED", "dropped: done elsewhere", str(d_n)))
        self.assertEqual(len(self.ledger_rows("N-1")), 1)
        w = tempo_fleet.load("W-1")
        self.assertEqual((w["status"], w["task_dir"]), ("WAITING", str(d_w)))

    def test_settle_dropped_takes_no_fleet_lock_inside_its_hold(self):
        # the claim is one write: it takes no lease, which a nested taker would wait for
        self.parked("L-1")
        old1 = tempo_fleet.update("L-1", task_dir=None, task=None)
        old2 = self.parked("L-2")[1]
        with mock.patch.object(tempo_state, "lease", side_effect=AssertionError("a lease was taken")), \
                mock.patch.object(tempo_fleet, "tell"):
            tempo_fleet.settle_dropped(old1)
            tempo_fleet.settle_dropped(old2)
        self.assertEqual(tempo_fleet.load("L-1")["status"], "ABORTED")
        self.assertEqual(tempo_fleet.load("L-2")["status"], "ABORTED")

    def test_settle_dropped_keeps_an_answer_or_resume_landing_first(self):
        old_a = self.parked("A-1")[1]
        tempo_fleet.wake(tempo_fleet.load("A-1"), "go", by_you=True)  # headless: records RELAUNCH with the words
        kept_a = {k: tempo_fleet.load("A-1").get(k) for k in ("status", "reason", "pending")}
        d, old_r = self.parked("R-2")
        state_seed.set_written(d, time.time() - 60)
        tempo_fleet.update("R-2", resumed_from="DROPPED", resumed_at=time.time() + 60)
        kept_r = {k: tempo_fleet.load("R-2").get(k) for k in ("status", "reason", "pending")}
        old_t = self.parked("T-2")[1]
        tempo_fleet.update("T-2", stop=True)
        kept_t = {k: tempo_fleet.load("T-2").get(k) for k in ("status", "reason", "pending")}
        self.assertEqual(kept_a["status"], "RELAUNCH")
        with mock.patch.object(tempo_fleet, "tell") as tell:
            for key, old, kept in (("A-1", old_a, kept_a), ("R-2", old_r, kept_r), ("T-2", old_t, kept_t)):
                tempo_fleet.settle_dropped(old)
                self.assertEqual({k: tempo_fleet.load(key).get(k) for k in ("status", "reason", "pending")}, kept, key)
                self.assertEqual(self.ledger_rows(key), [], key)
        tell.assert_not_called()

    def test_a_usage_limit_holds_the_queue(self):
        self.record(key="L-1", status="LIMIT", limit_until=time.time() + 600)
        rec = self.record(key="Q-1", status="QUEUED")
        tempo_fleet.queue_step(rec)
        self.assertIn("account usage limit until", tempo_fleet.load("Q-1")["reason"])


class NoTaskFolderStates(Base):
    """#281: a worker with no task folder ends FAILED "run ended with no task folder" when its session ends or stays
    quiet, and is not shown RUNNING while it sits idle after a resume."""

    R = "run ended with no task folder"

    def session(self, **terminal):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 1, "screen": "> ", **terminal}}}))

    def worker(self, quiet=True, began="RUNNING", fields=None, **terminal):
        t0 = time.time() - (7200 if quiet else 5)
        self.session(**terminal)
        return self.record(terminal="t1", created=t0, launched=t0, status=began,
                           runs=[{"start": t0, "backend": "hc", "terminal": "t1", "session_id": "sid", "turns": 1}],
                           **(fields or {}))

    def tmux_worker(self, quiet=True, screen="> ", live=True, **fields):
        t0 = time.time() - (7200 if quiet else 5)
        opts = {"@tempo-fleet": "K-1", "@tempo-fleet-run": "run1"}
        sessions = {"K-1": {"cwd": str(self.repo), "argv": [], "opts": opts, "screen": screen}} if live else {}
        put(self.fake / "tmux.json", json.dumps({"sessions": sessions, "sent": [], "absent": False}))
        return self.record(terminal="K-1", backend="tmux", created=t0, launched=t0, **fields)

    def look(self):
        got = tempo_fleet.tick(tempo_fleet.load("K-1"))
        return got, tempo_fleet.load("K-1")

    def rows(self):
        return [x for x in self.ledger_lines()[1:] if x.split("\t")[1] == "K-1"]

    def cli(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tempo_fleet, "ensure_supervisor"):
            try:
                got = tempo_fleet.main([str(x) for x in args])
            except SystemExit as e:
                got, text = 1, str(e.code)
                out.write(text)
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def assert_failed(self, rec, tail=""):
        self.assertEqual(rec["status"], "FAILED", rec["reason"])
        self.assertTrue(rec["reason"].startswith(self.R + tail), rec["reason"])
        self.assertTrue(rec["ended"])
        self.assertEqual(len(self.rows()), 1)

    # ---- the ends

    def test_an_idle_worker_fails_from_every_watched_status_and_keeps_its_session(self):
        for status in ("RUNNING", "STARTING", "STALLED", "WAITING", "BLOCKED"):
            with self.subTest(status):
                state_seed.drop_record("ledger")
                self.worker(began=status)
                got, rec = self.look()
                self.assertIsNone(got)
                self.assert_failed(rec, ": quiet for 45 min: hc attach t1")
                self.assertEqual(self.hc()["terms"]["t1"]["state"], "live")
                self.assertEqual(rec["notified"], f"FAILED|{rec['reason']}")
                self.assertTrue(rec["runs"][-1]["end"])

    def test_a_tmux_worker_that_ends_or_idles_with_no_task_folder_is_failed(self):
        for name, kw, tail in (("idle", {}, ": quiet for 45 min: tmux attach -t K-1"),
                               ("ended", {"live": False, "quiet": False}, ": the session ended: tmux attach -t K-1")):
            with self.subTest(name):
                state_seed.drop_record("ledger")
                self.tmux_worker(**kw)
                got, rec = self.look()
                self.assertIsNone(got)
                self.assert_failed(rec, tail)

    def test_a_headless_run_that_ends_with_no_task_folder_is_failed(self):
        for kinds, tail in ((["error"], " (error_during_execution"), (["quiet"], "")):
            with self.subTest(kinds):
                (self.fake / "claude-scenarios.json").write_text(json.dumps(kinds))
                key = f"PD-{kinds[0]}"
                self.fleet("start", key, "--repo", self.repo, "--backend", "headless", "--", "add a thing")
                rec = self.until(key, {"FAILED", "STALLED"})
                self.assertEqual(rec["status"], "FAILED", rec["reason"])
                if tail:
                    self.assertTrue(rec["reason"].startswith(self.R + " ("), rec["reason"])
                    self.assertIn("boom", rec["reason"])
                else:
                    self.assertEqual(rec["reason"], self.R)

    # ---- what keeps today's status

    def test_a_worker_that_waits_on_something_keeps_todays_status(self):
        banner = "Claude usage limit reached.\n"
        for name, kw, status in (
                ("waiting line", {"screen": "TEMPO WAITING: T-001 SPEC x.md\n> "}, "WAITING"),
                ("dialog", {"status": "blocked"}, "BLOCKED"),
                ("limit", {"screen": banner}, "LIMIT"),
                ("limit at the end", {"screen": banner, "state": "exited"}, "LIMIT"),
                ("claude did not start", {"screen": "PS C:\\repo> ", "turn": 0}, "STALLED")):
            with self.subTest(name):
                self.worker(**kw)
                self.assertEqual(self.look()[1]["status"], status)
                self.assertEqual(self.rows(), [])

    def test_a_backend_that_does_not_answer_and_a_session_that_is_not_ours_stall(self):
        self.worker()
        h = self.hc()
        h["flaky"] = True
        put(self.fake / "hc.json", json.dumps(h))
        self.assertEqual(self.look()[1]["status"], "STALLED")
        self.worker(labels={})
        self.assertEqual(self.look()[1]["status"], "STALLED")
        self.assertEqual(self.rows(), [])

    # ---- an end rests only on answers

    def answering(self, match, code=1, out="", times=None):
        """The fleet's next `times` calls (all, when None) that open with `match` answer `code` and `out`."""
        real, seen = tempo_fleet.run, []

        def run(cmd, *a, **k):
            if cmd[:2] == match and (times is None or len(seen) < times):
                seen.append(1)
                return subprocess.CompletedProcess(cmd, code, out, "timed out")
            return real(cmd, *a, **k)
        return mock.patch.object(tempo_fleet, "run", run)

    SCREEN = {"hc": ["hc", "read"], "tmux": ["tmux", "capture-pane"]}

    def on(self, backend, began="RUNNING", screen="> ", quiet=True):
        if backend == "hc":
            self.worker(began=began, screen=screen, quiet=quiet)
        else:
            self.tmux_worker(screen=screen, status=began, quiet=quiet)

    def test_a_screen_that_cannot_be_read_ends_no_worker(self):
        for backend in ("hc", "tmux"):
            with self.subTest(backend):
                self.on(backend, "WAITING", "TEMPO WAITING: T-001 SPEC x.md\n> ")
                with self.answering(self.SCREEN[backend]):
                    got, rec = self.look()
                self.assertIsNotNone(got)
                self.assertEqual((rec["status"], self.rows()), ("WAITING", []))
        with self.subTest("ended on a limit banner"):
            self.worker(state="exited", screen="Claude usage limit reached.\n", quiet=False)
            with self.answering(self.SCREEN["hc"]):
                got, rec = self.look()
            self.assertIsNotNone(got)
            self.assertEqual((rec["status"], self.rows()), ("RUNNING", []))
            self.assertFalse(rec["runs"][-1].get("end"))
            self.assertEqual(self.look()[1]["status"], "LIMIT")

    def test_a_session_that_is_gone_with_no_screen_ends_failed(self):
        for backend in ("hc", "tmux"):
            with self.subTest(backend):
                state_seed.drop_record("ledger")
                if backend == "hc":
                    self.worker(quiet=False)
                    put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {}}))
                else:
                    self.tmux_worker(live=False, quiet=False)
                got, rec = self.look()
                self.assertIsNone(got)
                self.assert_failed(rec, ": the session ended")

    def test_a_screen_that_stays_unreadable_past_the_stall_time_is_stalled(self):
        for backend in ("hc", "tmux"):
            with self.subTest(backend):
                state_seed.drop_record("ledger")
                self.on(backend)
                with self.answering(self.SCREEN[backend]):
                    got, rec = self.look()
                self.assertIsNotNone(got)
                self.assertEqual(rec["status"], "STALLED")
                self.assertIn("does not answer", rec["reason"])
                self.assertEqual(self.rows(), [])
                self.assert_failed(self.look()[1], ": quiet for 45 min")

    def test_a_tmux_screen_missed_once_does_not_end_a_working_session(self):
        self.on("tmux", screen="esc to interrupt")
        with self.answering(self.SCREEN["tmux"], times=1):
            got, rec = self.look()
        self.assertIsNotNone(got)
        self.assertEqual((rec["status"], self.rows()), ("RUNNING", []))

    def headless(self, quiet=False, alive=True, **fields):
        """A worker another supervisor started: only `ps` says whether its process runs."""
        proc = subprocess.Popen([PY, "-c", "import time; time.sleep(60)", "sid"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        if not alive:
            proc.kill()
            proc.wait()
        t0 = time.time() - (7200 if quiet else 5)
        self.record(backend="headless", pid=proc.pid, created=t0, launched=t0, runs=[{"start": t0}], **fields)
        return proc

    PS = ["ps", "-o"]

    def test_a_ps_that_does_not_answer_ends_no_headless_worker(self):
        self.headless()
        with self.answering(self.PS, code=127):
            got, rec = self.look()
        self.assertIsNotNone(got)
        self.assertEqual((rec["status"], self.rows()), ("RUNNING", []))
        self.assertFalse(rec["runs"][-1].get("end"))

    def test_a_ps_silent_past_the_stall_time_is_stalled_and_still_watched(self):
        for then in ("alive", "gone"):
            with self.subTest(then):
                proc = self.headless(quiet=True)
                with self.answering(self.PS, code=127):
                    got, rec = self.look()
                self.assertIsNotNone(got)
                self.assertEqual(rec["status"], "STALLED")
                self.assertIn("does not answer", rec["reason"])
                if then == "gone":
                    proc.kill()
                    proc.wait()
                got, rec = self.look()
                if then == "alive":
                    self.assertEqual(rec["status"], "RUNNING")
                    self.assertGreater(rec["last_working"], time.time() - 60)
                else:
                    self.assertIsNone(got)
                    self.assert_failed(rec)

    def test_a_run_log_that_cannot_be_read_ends_no_headless_worker(self):
        self.headless(alive=False)
        tempo_fleet.log_path("K-1", "jsonl").mkdir(parents=True)
        got, rec = self.look()
        self.assertIsNotNone(got)
        self.assertEqual((rec["status"], self.rows()), ("RUNNING", []))
        self.assertFalse(rec["runs"][-1].get("end"))

    def test_a_state_file_that_cannot_be_read_ends_no_worker(self):
        unread = self.repo / ".tempo" / "T-001" / "state.json"
        unread.mkdir(parents=True)
        for backend in ("hc", "tmux", "headless"):
            with self.subTest(backend):
                if backend == "hc":
                    self.worker(state="exited", quiet=False)
                elif backend == "tmux":
                    self.tmux_worker(live=False, quiet=False)
                else:
                    self.headless(alive=False)
                os.utime(unread)  # written after this record, however long the one before took
                got, rec = self.look()
                self.assertIsNotNone(got)
                self.assertEqual((rec["status"], self.rows()), ("RUNNING", []))

    # ---- an unreadable state.json: another task's when it is older than the record, else it holds only the end

    def unread_file(self, old):
        """A state.json that cannot be read (a folder); old: written before any record here was made."""
        p = self.repo / ".tempo" / "OLD-1" / "state.json"
        p.mkdir(parents=True, exist_ok=True)
        if old:
            os.utime(p, (time.time() - 86400,) * 2)
        return p

    LIMIT_SCREEN = "Claude usage limit reached.\n"

    def fresh(self, backend, began="RUNNING", quiet=False, screen="> ", ended=False, working=False, status="idle"):
        state_seed.drop_record("ledger")
        if backend == "hc":
            self.worker(began=began, quiet=quiet, screen=screen, state="exited" if ended else "live",
                        status="working" if working else status)
        elif backend == "tmux":
            self.tmux_worker(quiet=quiet, screen="esc to interrupt" if working else screen, live=not ended,
                             status=began)
        else:
            self.headless(quiet=quiet, alive=not ended, status=began)

    def limited_run(self):
        p = tempo_fleet.log_path("K-1", "jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"type": "rate_limit_event", "rate_limit_info": {
            "status": "rejected", "resetsAt": int(time.time()) + 600}}) + "\n")

    def judged(self, backend, want, **kw):
        with self.subTest(backend):
            self.fresh(backend, **kw)
            got, rec = self.look()
            self.assertEqual((rec["status"], self.rows()), (want, []), rec["reason"])
            return rec

    def working_is_running(self):
        for backend in ("hc", "tmux", "headless"):
            rec = self.judged(backend, "RUNNING", working=True, quiet=True)
            self.assertGreater(rec["last_working"], time.time() - 60)

    def dialog_is_blocked(self):
        self.judged("hc", "BLOCKED", status="blocked")

    def waiting_line_waits(self):
        for backend in ("hc", "tmux"):
            self.judged(backend, "WAITING", screen="TEMPO WAITING: T-001 SPEC x.md\n> ")

    def limit_is_a_limit(self):
        for backend in ("hc", "tmux"):
            self.judged(backend, "LIMIT", screen=self.LIMIT_SCREEN)
        self.limited_run()
        self.judged("headless", "LIMIT", ended=True)
        tempo_fleet.log_path("K-1", "jsonl").unlink()

    def test_an_old_unreadable_state_file_leaves_a_working_worker_running(self):
        self.unread_file(old=True)
        self.working_is_running()

    def test_an_old_unreadable_state_file_leaves_a_dialog_blocked(self):
        self.unread_file(old=True)
        self.dialog_is_blocked()

    def test_an_old_unreadable_state_file_leaves_a_waiting_line_waiting(self):
        self.unread_file(old=True)
        self.waiting_line_waits()

    def test_an_old_unreadable_state_file_leaves_a_limit_a_limit(self):
        self.unread_file(old=True)
        self.limit_is_a_limit()

    def test_an_old_unreadable_state_file_lets_typed_words_go_starting_then_stalled(self):
        self.unread_file(old=True)
        for backend in ("hc", "tmux"):
            with self.subTest(backend):
                self.fresh(backend)
                tempo_fleet.update("K-1", sent_at=time.time(), last_working=time.time() - 1)
                self.assertEqual(self.look()[1]["status"], "STARTING")
                tempo_fleet.update("K-1", sent_at=time.time() - tempo_fleet.DONE_GRACE - 1,
                                   last_working=time.time() - tempo_fleet.DONE_GRACE - 2)
                self.assertEqual(self.look()[1]["status"], "STALLED")

    def test_an_old_unreadable_state_file_lets_a_quiet_worker_fail(self):
        self.unread_file(old=True)
        for backend in ("hc", "tmux"):
            with self.subTest(backend):
                self.fresh(backend, quiet=True)
                got, rec = self.look()
                self.assertIsNone(got)
                self.assert_failed(rec, ": quiet for 45 min")

    def test_an_old_unreadable_state_file_lets_an_ended_worker_fail(self):
        self.unread_file(old=True)
        for backend in ("hc", "tmux", "headless"):
            with self.subTest(backend):
                self.fresh(backend, ended=True)
                got, rec = self.look()
                self.assertIsNone(got)
                self.assert_failed(rec)

    def test_a_state_file_that_could_be_its_own_holds_only_the_end(self):
        self.unread_file(old=False)
        self.working_is_running()
        self.dialog_is_blocked()
        self.waiting_line_waits()
        self.limit_is_a_limit()

    def test_an_end_held_past_the_stall_time_is_stalled_naming_the_file(self):
        path = self.unread_file(old=False)
        cases = [(b, ended) for b in ("hc", "tmux") for ended in (False, True)] + [("headless", True)]
        for began in ("RUNNING", "WAITING", "STALLED"):
            for backend, ended in cases:
                with self.subTest(began=began, backend=backend, ended=ended):
                    path.mkdir(parents=True, exist_ok=True)
                    self.fresh(backend, began=began, quiet=True, ended=ended)
                    got, rec = self.look()
                    self.assertIsNotNone(got)
                    self.assertEqual((rec["status"], self.rows()), ("STALLED", []), rec["reason"])
                    self.assertIn(f"quiet for 45 min and {path} cannot be read, so the worker is not ended", rec["reason"])
                    self.assertNotIn("backend", rec["reason"])
                    self.assertEqual(rec["notified"], f"STALLED|{rec['reason']}")
                    if backend == "headless":
                        self.assertFalse(rec["runs"][-1].get("end"))
                    with mock.patch.object(tempo_fleet, "tell", side_effect=AssertionError("told twice")):
                        self.assertEqual(self.look()[1]["status"], "STALLED")
                    path.rmdir()
                    got, rec = self.look()
                    self.assertIsNone(got)
                    self.assert_failed(rec)

    def test_resume_of_such_a_worker_whose_backend_does_not_answer_launches_nothing(self):
        for backend, match, reply in (("hc", ["hc", "get"], {"code": 0, "out": "not json"}),
                                      ("tmux", ["tmux", "has-session"], {"code": 127})):
            with self.subTest(backend):
                self.on(backend, "FAILED")
                tempo_fleet.update("K-1", reason=self.R)
                with self.answering(match, **reply):
                    self.cli("resume", "K-1", code=1)
                self.assertEqual(tempo_fleet.load("K-1")["status"], "FAILED")
                if backend == "hc":
                    self.assertEqual(list(self.hc()["terms"]), ["t1"])
                    put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {}}))
                else:
                    put(self.fake / "tmux.json", json.dumps({"sessions": {}, "sent": [], "absent": False}))
                self.cli("resume", "K-1")
                self.assertEqual(tempo_fleet.load("K-1")["status"], "RELAUNCH")

    def test_a_session_that_only_could_not_be_asked_is_not_ended(self):
        """One call that fails to ask reads as gone in a plain probe; the worker is not failed for it."""
        real = tempo_fleet.run

        def once(match, **reply):
            seen = []

            def run(cmd, *a, **k):
                if not seen and cmd[:2] == match:
                    seen.append(1)
                    return subprocess.CompletedProcess(cmd, reply["code"], reply.get("out", ""), "timed out")
                return real(cmd, *a, **k)
            return mock.patch.object(tempo_fleet, "run", run)

        def always(match, **reply):
            def run(cmd, *a, **k):
                if cmd[:2] == match:
                    return subprocess.CompletedProcess(cmd, reply["code"], reply.get("out", ""), "timed out")
                return real(cmd, *a, **k)
            return mock.patch.object(tempo_fleet, "run", run)

        for backend, match, reply in (("tmux", ["tmux", "has-session"], {"code": 127}),
                                      ("hc", ["hc", "get"], {"code": 0, "out": "not json"})):
            for times in (once, always):
                with self.subTest(backend=backend, times=times.__name__):
                    if backend == "tmux":
                        self.tmux_worker(quiet=False)
                    else:
                        self.worker(quiet=False)
                    with times(match, **reply):
                        got, rec = self.look()
                    self.assertIsNotNone(got)
                    self.assertEqual(rec["status"], "RUNNING", rec["reason"])
                    self.assertEqual(self.rows(), [])
                    self.assertFalse(rec["runs"][-1:] and rec["runs"][-1].get("end"))

    def test_a_worker_with_a_task_folder_keeps_todays_stalled_rules(self):
        d = self.task("K-1")
        for name, kw in (("quiet", {}), ("ended", {"state": "exited"}),
                         ("state cannot be read", {})):
            with self.subTest(name):
                self.worker(fields={"task": "T-001", "task_dir": str(d), "fleet": {**tempo_fleet.DEFAULTS,
                                                                                 "stall_minutes": 1}}, **kw)
                if name == "state cannot be read":
                    state_seed.break_state(d)
                for f in d.iterdir():
                    os.utime(f, (time.time() - 7200,) * 2)
                state_seed.set_written(d, time.time() - 7200, events=True)
                self.assertEqual(self.look()[1]["status"], "STALLED")
                self.assertEqual(self.rows(), [])

    def test_a_task_the_store_cannot_read_is_named_as_a_task_not_as_a_state_file(self):
        d = self.task("K-1")
        state_seed.set_written(d, time.time() - 7200, events=True)
        state_seed.break_state(d)
        self.fresh("headless", quiet=True, ended=True)
        tempo_fleet.update("K-1", task="T-001", task_dir=str(d))
        got, rec = self.look()
        self.assertEqual(rec["status"], "STALLED", rec["reason"])
        self.assertIn(f"the state of the task in {d} cannot be read", rec["reason"])
        self.assertNotIn("state.json", rec["reason"])

    # ---- after a resume

    def resumed(self):
        self.worker(began="STALLED")
        self.cli("resume", "K-1", "--", "go on")
        self.set_hc("t1", status="idle")

    def test_resume_types_and_shows_starting_until_the_session_is_seen_working(self):
        self.worker(began="FAILED", fields={"reason": self.R, "ended": time.time()})
        out = self.cli("resume", "K-1", "--", "go on")
        self.assertIn("SENT: K-1", out)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["ended"], rec["reason"]), ("STARTING", None, None))
        self.assertEqual(self.look()[1]["status"], "RUNNING")  # the fake's send leaves it working

    def test_a_resumed_worker_not_seen_at_work_waits_the_grace_then_stalls_and_later_fails(self):
        self.resumed()
        rec = self.look()[1]
        self.assertEqual((rec["status"], rec["reason"]), ("STARTING", None))
        tempo_fleet.update("K-1", sent_at=time.time() - tempo_fleet.DONE_GRACE - 1)
        got, rec = self.look()
        self.assertIsNotNone(got)
        self.assertEqual((rec["status"], rec["reason"]),
                         ("STALLED", "idle after a resume, before the task folder existed: hc attach t1"))
        self.assertEqual(rec["notified"], f"STALLED|{rec['reason']}")
        with mock.patch.object(tempo_fleet, "update_if", side_effect=AssertionError("an unchanged record")):
            self.assertEqual(self.look()[1]["status"], "STALLED")
        old = time.time() - 46 * 60
        tempo_fleet.update("K-1", sent_at=old, last_working=old, launched=old, created=old)
        self.assert_failed(self.look()[1], ": quiet for 45 min")

    def test_answer_on_a_waiting_worker_with_no_task_folder_shows_starting(self):
        self.worker(began="WAITING", screen="")
        self.cli("answer", "K-1", "--", "option a")
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STARTING")

    def test_resume_into_a_dialog_sends_nothing_and_the_worker_stays_failed(self):
        self.worker(began="FAILED", fields={"reason": self.R})
        self.set_hc("t1", status="blocked")
        out = self.cli("resume", "K-1", "--", "go on", code=1)
        self.assertIn("NOT SENT: K-1 the session shows a dialog", out)
        self.assertEqual(self.hc()["sent"], [])
        self.assertEqual(tempo_fleet.load("K-1")["status"], "FAILED")

    def test_a_task_folder_that_appears_after_the_failure_is_resumed_by_its_id(self):
        self.worker(began="FAILED", fields={"reason": self.R})
        self.task("K-1")
        self.assertEqual(self.look()[1]["status"], "FAILED")
        self.cli("resume", "K-1")
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001"]])
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["task"]), ("RUNNING", "T-001"))
        self.assertEqual(self.look()[1]["status"], "RUNNING")

    # ---- races: a resume, an answer or a stop that lands while a look decides wins

    def during(self, cls, name, change):
        """Run `change` once, after the look's next call of `cls.name`."""
        real, seen = getattr(cls, name), []

        def call(*a, **k):
            got = real(*a, **k)
            if not seen:
                seen.append(1)
                change()
            return got
        p = mock.patch.object(cls, name, call)
        p.start()
        self.addCleanup(p.stop)
        return p

    def changes(self):
        yield "resume", {"status": "STARTING", "sent_at": time.time()}
        yield "answer", {"status": "RELAUNCH", "pending": "x"}
        yield "stop", {"stop": True}

    def test_a_change_during_the_look_is_kept_over_the_failure_or_the_next_status(self):
        cases = (("ended", {"state": "exited"}, "probe", "RUNNING"),
                 ("idle", {}, "read", "RUNNING"),
                 ("idle after a resume", {}, "read", "RUNNING"),
                 ("running", {}, "read", "BLOCKED"))
        for case, kw, method, began in cases:
            for name, change in self.changes():
                with self.subTest(case=case, change=name):
                    fields = {}
                    if case == "idle after a resume":
                        fields = {"sent_at": time.time() - 120, "last_working": time.time() - 120}
                    self.worker(began=began, quiet=case not in ("idle after a resume", "running"), fields=fields, **kw)
                    p = self.during(tempo_fleet.Hc, method, lambda: tempo_fleet.update("K-1", **change))
                    got, rec = self.look()
                    p.stop()
                    self.assertIsNotNone(got)
                    self.assertEqual(rec["status"], change.get("status", began))
                    self.assertEqual(self.rows(), [])
                    self.assertFalse(str(rec.get("notified") or "").startswith(("FAILED", "STALLED")))

    def test_a_change_during_a_headless_look_is_kept_over_the_failure(self):
        for name, change in self.changes():
            with self.subTest(name):
                self.record(backend="headless", runs=[{"start": time.time() - 60}])
                p = self.during(tempo_fleet, "read_run_log", lambda: tempo_fleet.update("K-1", **change))
                got, rec = self.look()
                p.stop()
                self.assertIsNotNone(got)
                self.assertEqual(rec["status"], change.get("status", "RUNNING"))
                self.assertEqual(self.rows(), [])

    def test_words_typed_while_the_failure_is_written_keep_the_supervisor(self):
        self.worker(state="exited")
        looks = []

        def typed():  # wake()'s commit lands after the FAILED write
            self.set_hc("t1", state="live", status="idle")
            rec = tempo_fleet.load("K-1")
            at = time.time()
            tempo_fleet.update(rec["key"], status="STARTING", last_working=at, sent_at=at, ended=None, reason=None)

        self.during(tempo_fleet, "ledger", typed)

        def sleep(key, seconds):
            looks.append(tempo_fleet.load(key)["supervisor_pid"])
            tempo_fleet.update(key, stop=True)

        handler = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, handler)
        with mock.patch.object(tempo_fleet, "sleep_until", sleep):
            self.assertEqual(tempo_fleet.supervise("K-1"), 0)
        self.assertEqual(looks, [os.getpid()])
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STARTING")
        tempo_fleet.update("K-1", supervisor_pid=None)  # this process: not one to kill at the cleanup

    # ---- stop

    def failed(self, backend, live=True):
        fields = {"reason": f"{self.R}: quiet for 45 min", "ended": time.time()}
        if backend == "hc":
            self.worker(began="FAILED", fields=fields, state="live" if live else "exited")
        else:
            self.tmux_worker(live=live, status="FAILED", **fields)

    def open_session(self, backend):
        if backend == "hc":
            return self.hc()["terms"].get("t1", {}).get("state") == "live"
        return "K-1" in json.loads((self.fake / "tmux.json").read_text())["sessions"]

    def test_stop_closes_the_open_session_of_such_a_worker_and_leaves_it_failed(self):
        self.notifier_on()
        for backend in ("hc", "tmux"):
            for live in (True, False):
                with self.subTest(backend=backend, live=live):
                    self.failed(backend, live)
                    before = tempo_fleet.load("K-1")
                    out = self.cli("stop", "K-1")
                    self.assertEqual(out.strip(), "STOP: K-1 already FAILED" + ("; closed its session" if live else ""))
                    self.assertFalse(self.open_session(backend))
                    self.assertEqual(tempo_fleet.load("K-1"), before)
                    self.assertEqual(self.cli("stop", "K-1").strip(), "STOP: K-1 already FAILED")
                    self.assertEqual((self.rows(), self.notes()), ([], ""))

    def test_stop_leaves_a_session_it_cannot_ask_or_does_not_own(self):
        for backend in ("hc", "tmux"):
            for case in ("silent", "not ours"):
                with self.subTest(backend=backend, case=case):
                    self.failed(backend)
                    f = self.fake / f"{backend}.json"
                    s = json.loads(f.read_text())
                    if case == "silent":
                        s["flaky" if backend == "hc" else "absent"] = True
                    elif backend == "hc":
                        s["terms"]["t1"]["labels"] = {}
                    else:
                        s["sessions"]["K-1"]["opts"] = {}
                    f.write_text(json.dumps(s))
                    before = tempo_fleet.load("K-1")
                    out = self.cli("stop", "K-1")
                    self.assertIn("STOP: K-1 already FAILED; " + ("could not end the session, it may still run"
                                                                 if case == "silent" else "left the session alone"), out)
                    if case == "silent":
                        self.assertIn("attach", out)
                    s = json.loads(f.read_text())
                    self.assertTrue(s.get("terms", s.get("sessions")))
                    self.assertEqual(tempo_fleet.load("K-1"), before)
                    self.assertEqual(self.rows(), [])

    def test_stop_leaves_the_session_of_any_other_failed_worker(self):
        self.worker(began="FAILED", fields={"reason": "tests fail"})
        self.assertEqual(self.cli("stop", "K-1").strip(), "STOP: K-1 already FAILED")
        self.assertEqual(self.hc()["terms"]["t1"]["state"], "live")


class WorkerEnv(Base):
    def test_a_worker_gets_the_variables_that_name_the_store(self):
        kept = {"TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json"),
                "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_CHECKOUT_STORE": "1",
                "XDG_CONFIG_HOME": str(self.tmp / "xdg")}
        rec = {"key": "K-1", "fleet": {}}
        for headless in (True, False):
            with self.subTest(headless=headless), mock.patch.dict(os.environ, kept):
                env = tempo_fleet.worker_env(rec, headless=headless)
                self.assertEqual({k: env.get(k) for k in kept}, kept)


class StoreBusy(Base):
    """AC-4: a write that cannot get the store's lock raises StoreError; no look takes that for a task that is gone."""

    def test_a_busy_store_never_ends_a_worker(self):
        d = self.task("K-1")
        t0 = time.time() - 7200
        for backend in ("hc", "tmux", "headless"):
            with self.subTest(backend):
                state_seed.drop_record("ledger")
                if backend == "hc":
                    put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {}}))
                    terminal = "t1"
                else:
                    put(self.fake / "tmux.json", json.dumps({"sessions": {}, "sent": [], "absent": False}))
                    terminal = "K-1"
                self.record(backend=backend, terminal=terminal, created=t0, launched=t0, status="RUNNING",
                            task="T-001", task_dir=str(d), supervisor_pid=None, pid=None,
                            runs=[{"start": t0, "end": t0 + 1, "backend": backend, "session_id": "sid", "turns": 1}])
                busy = tempo_state.StoreError("the TEMPO database store.db is busy")
                with mock.patch.object(tempo_state, "_locate", side_effect=busy):
                    wait = tempo_fleet.tick(tempo_fleet.load("K-1"))
                self.assertIsNotNone(wait)
                rec = tempo_fleet.load("K-1")
                self.assertNotIn(rec["status"], tempo_fleet.ENDED, rec["reason"])
                self.assertFalse(rec.get("ended"))


class Stop(Base):
    def test_stop_ends_only_its_session_and_marks_the_task_aborted(self):
        put(self.fake / "hc.json", json.dumps({"next": 5, "sent": [], "terms": {"t4": {
            "address": "t4", "labels": {}, "state": "live", "status": "working", "turn": 2, "screen": ""}}}))
        self.fleet("start", "PD-7", "--repo", self.repo, "--", "add a thing")
        d = self.task("PD-7")
        out = self.fleet("stop", "PD-7")
        self.assertIn("STOP: PD-7 ABORTED", out)
        self.assertNotIn("t5", self.hc()["terms"])
        self.assertEqual(self.hc()["terms"]["t4"]["state"], "live")  # someone else's terminal
        st = tempo_state.read(d)
        self.assertEqual(st["status"], "ABORTED")
        self.assertIn("tempo_fleet stop", st["next"])
        rec = tempo_fleet.load("PD-7")
        self.assertEqual(rec["status"], "ABORTED")
        self.assertFalse(tempo_fleet.sup_alive({**rec, "supervisor_pid": rec.get("supervisor_pid")}))
        self.assertIn("ABORTED", "\n".join(self.ledger_lines()))
        self.assertIn("already ABORTED", self.fleet("stop", "PD-7"))

    def test_the_state_command_of_a_stop_starts_no_import(self):
        d = self.task("PD-8")
        self.record(key="PD-8", backend="headless", task="T-001", task_dir=str(d))
        real, calls = tempo_fleet.run, []

        def run(cmd, *args, **kw):
            calls.append(cmd)
            return real(cmd, *args, **kw)

        with mock.patch.object(tempo_fleet, "run", run), contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.stop_one("PD-8")
        [set_] = [c for c in calls if str(tempo_fleet.STATE_PY) in c]
        self.assertEqual(set_[2:4], ["--no-import", "set"])

    def test_finish_dropped_task_records_aborted(self):
        d = self.task("PD-8")
        self.state("set", d, "--status", "RUNNING")
        st = tempo_state.read(d)
        st.update(status="DROPPED", dropped={"why": "gone stale"})
        rec = self.record(key="PD-8", backend="headless", task="T-001", task_dir=str(d))
        self.assertIn("DROPPED", tempo_fleet.TASK_ENDED)
        tempo_fleet.finish(rec, st)
        rec = tempo_fleet.load("PD-8")
        self.assertEqual(rec["status"], "ABORTED")
        self.assertEqual(rec["reason"], "dropped: gone stale")
        self.assertIn("ABORTED", "\n".join(self.ledger_lines()))
        self.assertNotIn("DROPPED", "\n".join(self.ledger_lines()))

    def test_an_orphan_shows_and_repair_takes_it_over(self):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "working", "turn": 2, "screen": ""}}}))
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        self.record(terminal="t1", supervisor_pid=dead.pid)
        self.assertIn("K-1  ORPHANED", self.fleet("status"))
        self.assertIn("REPAIRED: K-1", self.fleet("repair"))
        rec = tempo_fleet.load("K-1")
        self.assertTrue(tempo_fleet.sup_alive(rec))
        self.assertIn("K-1  RUNNING", self.fleet("status"))
        self.assertIn("REPAIR: nothing orphaned", self.fleet("repair"))

    def test_a_bare_resume_of_a_task_waiting_on_you_resends_your_answer_or_refuses(self):
        # The answer went in, then a usage limit past the cap stalled the worker before the session recorded it.
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": ""}}}))
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation: COSTLY\n")
        self.state("wait", d, "esc-1.md")
        q = tempo_fleet.asked(tempo_state.read(d))
        self.record(terminal="t1", task="T-001", task_dir=str(d), status="STALLED",
                    reason="usage limit resets at X, past the 6 h cap", answered=q, answer="take option b")
        self.fleet("resume", "K-1")
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 take option b"]])
        # No answer on record: a bare resume is refused, nothing is typed in.
        self.fleet("stop", "K-1")
        self.state("set", d, "--status", "RUNNING")
        self.state("wait", d, "esc-1.md")
        self.record(terminal="t1", task="T-001", task_dir=str(d), status="WAITING", reason="a question")
        out = self.fleet("resume", "K-1", code=1)
        self.assertIn("waits on you", out)
        self.assertIn("esc-1.md", out)
        self.assertEqual(len(self.hc()["sent"]), 1)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")

    def test_a_resumed_stopped_session_is_watched_until_its_resume_writes_the_state(self):
        self.fleet("start", "PD-7", "--repo", self.repo, "--", "add a thing")
        d = self.task("PD-7")
        self.assertIn("STOP: PD-7 ABORTED", self.fleet("stop", "PD-7"))
        # the supervisor may not have launched the new run yet when resume prints: RELAUNCH, then STARTING
        self.assertRegex(self.fleet("resume", "PD-7"), r"PD-7  (RELAUNCH|STARTING|RUNNING)")
        self.until("PD-7", {"RUNNING"})
        time.sleep(2)  # several polls: the old ABORTED in state.json is not the new session's end
        rec = tempo_fleet.load("PD-7")
        self.assertEqual(rec["status"], "RUNNING", (tempo_fleet.log_path("PD-7").read_text()))
        self.assertTrue(tempo_fleet.sup_alive(rec))
        self.assertEqual("\n".join(self.ledger_lines()).count("ABORTED"), 1)
        time.sleep(0.05)
        self.state("set", d, "--status", "RUNNING")  # resume step 5.2
        self.state("set", d, "--pr", "https://github.com/o/r/pull/3")
        self.state("set", d, "--stage", "DONE")
        self.until("PD-7", {"DONE"})


class SessionEdges(Base):
    def done_task(self):
        d = self.task("K-1")
        self.state("set", d, "--pr", "https://github.com/o/r/pull/7")
        self.state("set", d, "--stage", "DONE")
        state_seed.set_written(d, time.time() - 120, events=True)
        return d

    def test_a_bare_resume_of_a_done_task_in_a_live_session_is_done_again(self):
        # resume 5.3: the session says the task is done, writes nothing and sits idle; it never stalls
        d = self.done_task()
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": "T-001 is DONE"}}}))
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), resumed_from="DONE", resumed_at=time.time() - 10,
                          last_working=time.time() - 5, fleet={**tempo_fleet.DEFAULTS, "stall_minutes": 45})
        with mock.patch.object(tempo_fleet, "DONE_GRACE", 1.0):
            self.assertIsNone(tempo_fleet.tick(rec))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "DONE")
        self.assertNotIn("t1", self.hc()["terms"])

    def test_a_typed_resume_gets_a_grace_before_its_turn_starts(self):
        d = self.done_task()
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": ""}}}))
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), resumed_from="DONE", resumed_at=time.time() - 1,
                          last_working=time.time())
        self.assertIsNotNone(tempo_fleet.tick(rec))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RUNNING")

    def test_an_hc_server_that_fails_for_a_moment_is_not_the_sessions_end(self):
        d = self.task("K-1")
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "flaky": True, "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "working", "turn": 4, "screen": ""}}}))
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), runs=[{"start": time.time() - 60}])
        self.assertIsNotNone(tempo_fleet.tick(rec))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "RUNNING")
        self.assertFalse(rec["runs"][-1].get("end"))
        with self.assertRaises(tempo_fleet.Unreachable):
            tempo_fleet.wake(rec, "words")  # never a second session next to one that may still run
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RUNNING")
        out = self.fleet("stop", "K-1")
        self.assertIn("could not end the session, it may still run", out)
        self.assertIn("hc attach t1", out)
        s = self.hc()
        s["flaky"] = False
        put(self.fake / "hc.json", json.dumps(s))
        self.assertIsNone(tempo_fleet.Hc().info({"terminal": "t9", "key": "K-1", "run_id": "run1"}))  # not_found: gone

    def test_an_hc_server_that_stays_down_still_stalls_the_worker_and_tells_you(self):
        self.notifier_on()
        d = self.task("K-1")
        old = time.time() - 4 * 3600
        state_seed.set_written(d, old, events=True)
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "flaky": True, "terms": {}}))
        rec = self.record(terminal="t1", task="T-001", task_dir=str(d), runs=[{"start": old}], last_working=old,
                          launched=old)
        for _ in range(3):
            self.assertIsNotNone(tempo_fleet.tick(tempo_fleet.load("K-1")))  # it keeps looking
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "STALLED")
        self.assertIn("does not answer", rec["reason"])
        self.assertIn("hc attach t1", rec["reason"])
        self.assertFalse(rec["runs"][-1].get("end"))  # not read as the session's end
        self.assertEqual(self.notes().count("does not answer"), 1)  # told once, not on every poll
        # the server answers again and the session works: the worker runs again
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "working", "turn": 4, "screen": ""}}}))
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual((tempo_fleet.load("K-1")["status"], tempo_fleet.load("K-1")["reason"]), ("RUNNING", None))


    def _backend_down_for_hours(self, d):
        old = time.time() - 4 * 3600
        state_seed.set_written(d, old, events=True)
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "flaky": True, "terms": {}}))
        return old

    def test_an_hc_server_that_stays_down_leaves_a_worker_stopped_for_you_waiting(self):
        self.notifier_on()
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        old = self._backend_down_for_hours(d)
        why = "TEMPO WAITING: T-001 GATE-SPEC esc-1.md"
        self.record(terminal="t1", task="T-001", task_dir=str(d), runs=[{"start": old}], last_working=old,
                    launched=old, status="WAITING", reason=why)
        for _ in range(2):
            self.assertIsNotNone(tempo_fleet.tick(tempo_fleet.load("K-1")))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["reason"]), ("WAITING", why))
        self.assertNotIn("does not answer", self.notes())

    def test_an_hc_server_that_stays_down_leaves_a_ci_wait_worker_parked(self):
        self.notifier_on()
        d = self.task("K-1")
        old = self._backend_down_for_hours(d)
        self.record(terminal="t1", task="T-001", task_dir=str(d), runs=[{"start": old}], last_working=old,
                    launched=old, status="CI-WAIT", reason="CI-WAIT: watch PR 7")
        self.assertIsNotNone(tempo_fleet.tick(tempo_fleet.load("K-1")))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["reason"]), ("CI-WAIT", "CI-WAIT: watch PR 7"))
        self.assertNotIn("does not answer", self.notes())


class Watch(Base):
    """#200: one long-lived fleet-wide watcher (`status --watch`) prints one line per change of any worker, survives
    answers and resumes, and never exits on a change. Driven in-process: each poll's sleep applies the next scripted
    change, so nothing really sleeps."""

    def run_watch(self, steps, **kw):
        steps = list(steps)

        def sleep(_s):
            if not steps:
                raise AssertionError("the watcher did not exit")
            steps.pop(0)()

        out = io.StringIO()
        # the fleet's own `time` only: the global `time.sleep` is also what a subprocess wait (repo_id's git) calls
        clock = mock.Mock(wraps=tempo_fleet.time)
        clock.sleep.side_effect = sleep
        with mock.patch.object(tempo_fleet, "time", clock), contextlib.redirect_stdout(out):
            code = tempo_fleet.watch(**kw)
        self.assertEqual(code, 0)
        return out.getvalue().splitlines()

    def worker(self, key, tid):
        d = self.task(key, tid)
        self.record(key, task=tid, task_dir=str(d), terminal="t1")
        return d

    def set(self, key, **fields):
        tempo_fleet.update(key, **fields)

    def test_one_task_that_cannot_be_read_is_named_once_and_the_others_are_reported(self):
        for here in (False, True):  # a worker another session started, and one this session started
            with self.subTest(started_here=here):
                a = self.worker("A-1", "T-001")
                self.worker("B-2", "T-002")
                tempo_fleet.update("A-1", status="STALLED", started_by=tempo_fleet.session_id() if here else "other")
                tempo_fleet.update("B-2", status="STALLED", reason="first")
                state_seed.break_state(a)
                seen, mine = {}, {}

                def poll():
                    mine.clear()
                    lines, live = tempo_fleet.watch_step(seen, 0, mine)
                    with tempo_state.lease("fleet-watch:all"):
                        own, moved, memory = tempo_fleet.record_mine(mine)
                    if memory is not None:
                        tempo_fleet._save_session(memory)
                    self.assertTrue(live)
                    return lines + own

                first = "\n".join(poll())
                self.assertIn("B-2", first)
                self.assertEqual(first.count("A-1  UNREADABLE"), 1, first)
                self.assertEqual(poll(), [])
                tempo_fleet.update("B-2", status="FAILED", ended=time.time())
                third = "\n".join(poll())
                self.assertIn("B-2", third)
                self.assertNotIn("A-1", third)
                state_seed.mend_state(a)
                shutil.rmtree(self.repo / ".tempo")

    def test_a_wait_on_one_key_prints_the_record_as_it_is_after_the_state_was_read(self):
        self.worker("A-1", "T-001")
        tempo_fleet.update("A-1", status="BLOCKED", supervisor_pid=os.getpid())
        real = tempo_fleet.task_state

        def moved(rec):  # its supervisor moves on while the state is read
            tempo_fleet.update("A-1", status="FAILED")
            return real(rec)

        with mock.patch.object(tempo_fleet, "task_state", moved):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                tempo_fleet.main(["status", "--wait", "A-1"])
        self.assertTrue(out.getvalue().startswith("A-1  FAILED  "), out.getvalue())

    def test_a_list_gives_the_others_beside_a_task_that_cannot_be_read(self):
        a = self.worker("A-1", "T-001")
        self.worker("B-2", "T-002")
        state_seed.break_state(a)
        got = {r["key"]: r for r in json.loads(self.fleet("status", "--json"))}
        self.assertIn("cannot be read", got["A-1"]["task_unreadable"])
        self.assertNotIn("task_unreadable", got["B-2"])
        self.assertTrue(got["B-2"]["task_next"])
        out = self.fleet("status")
        self.assertIn("A-1  ", out)
        self.assertIn("B-2  ", out)

    def test_every_change_of_every_worker_is_one_event_and_an_answer_needs_no_rearm(self):
        a = self.worker("A-1", "T-001")
        self.worker("B-2", "T-002")
        (a / "esc-1.md").write_text("# Escalation\n")
        (a / "esc-2.md").write_text("# Escalation\n")

        def ask(f):
            def go():
                self.state("wait", a, f)
                self.set("A-1", status="WAITING")
            return go

        def answer():  # what `answer` leaves behind: the wait cleared, the worker running again
            self.state("wait", a, "--clear")
            self.set("A-1", status="RUNNING")

        def ask_again_and_stall():
            ask("esc-2.md")()
            self.set("B-2", status="STALLED", reason="quiet for 45 min")

        def finish():
            self.state("wait", a, "--clear")
            self.set("A-1", status="DONE")
            self.set("B-2", status="DONE")

        lines = self.run_watch([ask("esc-1.md"), lambda: None, answer, lambda: None, ask_again_and_stall, finish])
        heads = [x.split("  ")[:2] for x in lines if not x.startswith(("TEMPO WAITING", "FLEET"))]
        self.assertEqual(heads, [["A-1", "WAITING"], ["A-1", "WAITING"], ["B-2", "STALLED"], ["A-1", "DONE"],
                                 ["B-2", "DONE"]])
        waits = [x for x in lines if x.startswith("TEMPO WAITING")]
        self.assertEqual(waits, [f"TEMPO WAITING: T-001 TRIAGE {a.as_posix()}/esc-1.md",
                                 f"TEMPO WAITING: T-001 TRIAGE {a.as_posix()}/esc-2.md"])
        self.assertTrue(lines[-1].startswith("FLEET: no worker is live"), lines)
        # each WAITING line comes right before its question
        self.assertTrue(lines[lines.index(waits[0]) - 1].startswith("A-1  WAITING"))

    def test_a_watcher_started_again_reports_what_changed_meanwhile_and_nothing_twice(self):
        self.record("OLD", status="DONE", created=time.time() - 3600)  # ended before any watcher: not news
        self.record("A-1", status="WAITING", reason="a question")
        self.record("B-2", status="RUNNING")
        first = self.run_watch([], once=True)
        self.assertEqual([x.split("  ")[0] for x in first], ["A-1"])
        # between two watchers (a Monitor expired), B stalls and a new worker starts and fails
        self.set("B-2", status="STALLED")
        self.record("C-3", status="FAILED", created=time.time())
        second = self.run_watch([], once=True)
        self.assertEqual(sorted(x.split("  ")[0] for x in second), ["B-2", "C-3"])
        # a key used again is a new worker: its end is reported even if the old one ended the same way
        self.set("B-2", status="DONE")
        self.set("A-1", status="DONE")
        third = self.run_watch([])
        self.assertEqual([x.split("  ")[:2] for x in third[:-1]], [["A-1", "DONE"], ["B-2", "DONE"]])
        self.record("A-1", status="DONE", created=time.time())
        fourth = self.run_watch([])
        self.assertEqual([x.split("  ")[:2] for x in fourth[:-1]], [["A-1", "DONE"]])

    def test_a_worker_resumed_that_ends_the_same_way_again_is_reported_again(self):
        """Review of #200: finish() clears resumed_at, so a worker that ended FAILED, was resumed and failed again
        before any poll saw it run looked unchanged. Every status change now counts (`moves`)."""
        self.record("A-1", status="FAILED", created=time.time() + 5)  # ended after the watcher's memory began
        first = self.run_watch([])
        self.assertEqual([x.split("  ")[:2] for x in first[:-1]], [["A-1", "FAILED"]])
        # between two watchers: resumed, and its new run fails within the gap
        self.set("A-1", status="RELAUNCH", resumed_from="FAILED", resumed_at=time.time())
        self.set("A-1", status="FAILED", resumed_from=None, resumed_at=None)
        second = self.run_watch([])
        self.assertEqual([x.split("  ")[:2] for x in second[:-1]], [["A-1", "FAILED"]])
        # and within one poll of a live watcher
        self.record("B-2", status="RUNNING", created=time.time())

        def resume_and_fail_again():
            self.set("A-1", status="RELAUNCH", resumed_at=time.time())
            self.set("A-1", status="FAILED", resumed_at=None)

        lines = self.run_watch([resume_and_fail_again, lambda: self.set("B-2", status="DONE")])
        heads = [x.split("  ")[:2] for x in lines if not x.startswith("FLEET")]
        self.assertEqual(heads, [["A-1", "FAILED"], ["B-2", "DONE"]])
        self.assertEqual(tempo_fleet.load("A-1")["moves"], 4)
        self.set("A-1", reason="same status")  # a write that moves nothing counts nothing
        self.assertEqual(tempo_fleet.load("A-1")["moves"], 4)

    def test_a_worker_started_while_the_watcher_is_about_to_end_keeps_it_running(self):
        """Review of #200: a start or resume during the watcher's last poll printed that the watcher runs, then the
        watcher ended on records read before it. It now looks again under the lock NOTIFY reads, and clears its pid
        when it ends."""
        self.record("A-1", status="RUNNING", created=time.time())
        notify = []
        real = tempo_fleet.pr_status

        def slow_gh(st, *a):  # while the poll reads A-1's PRs, `start NEW` runs
            if not notify:
                self.record("NEW", status="QUEUED", created=time.time())
                notify.append(tempo_fleet.rearm_line("NEW"))
            return real(st, *a)

        with mock.patch.object(tempo_fleet, "pr_status", side_effect=slow_gh):
            lines = self.run_watch([lambda: self.set("A-1", status="DONE"), lambda: self.set("NEW", status="DONE")])
        self.assertTrue(notify[0].endswith("nothing to start"), notify)
        heads = [x.split("  ")[:2] for x in lines if not x.startswith("FLEET")]
        self.assertEqual(heads, [["A-1", "DONE"], ["NEW", "DONE"]])  # NEW was not left silent
        self.assertTrue(lines[-1].startswith("FLEET: no worker is live"))
        self.assertIsNone(tempo_fleet.watch_file().get("pid"))
        self.assertEqual(tempo_fleet.rearm_line("NEW"), NO_WATCHER)  # an ended watcher is never named as running

    def test_a_newer_watcher_takes_over_and_the_older_one_ends(self):
        self.record("A-1", status="RUNNING")

        def newer():
            w = tempo_fleet.watch_file()
            w["pid"] = os.getpid() + 1
            tempo_fleet._save_watch(w)

        lines = self.run_watch([newer])
        self.assertEqual(lines, [f"FLEET: a newer watcher (pid {os.getpid() + 1}) took over; this one ends"])

    def test_notify_says_whether_the_watcher_runs(self):
        self.record("A-1", status="RUNNING")
        self.assertEqual(tempo_fleet.rearm_line("A-1"), NO_WATCHER)
        tempo_fleet._save_watch({"pid": os.getpid(), "beat": time.time(), "since": 0, "seen": {}})
        self.assertEqual(tempo_fleet.rearm_line("A-1"),
                         f"NOTIFY: the fleet watcher (pid {os.getpid()}) reports A-1's next change; nothing to start")
        tempo_fleet._save_watch({"pid": os.getpid(), "beat": time.time() - 600, "since": 0, "seen": {}})
        self.assertEqual(tempo_fleet.rearm_line("A-1"), NO_WATCHER)  # a watcher that stopped beating is gone

    def poll_waiting(self, **env):
        d = self.worker("A-1", "T-001")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.set("A-1", status="WAITING")
        import tempo_notify
        spawned = []
        with mock.patch.dict(os.environ, env), mock.patch.dict(tempo_notify._SETTINGS, clear=True), \
                mock.patch.dict(tempo_notify._GOOD, clear=True), \
                mock.patch.object(tempo_notify.tempo_os, "spawn", lambda args, **kw: spawned.append(args)):
            os.environ.pop("TEMPO_NOTIFY", None)
            os.environ.update(env)
            tempo_fleet.watch_step({}, 0)
        return d, spawned

    def test_poll_restarts_a_missing_hold_timer(self):
        d, spawned = self.poll_waiting()
        self.assertEqual([a[2:] for a in spawned], [["hold", str(d), "--seq", "1"]])

    def test_poll_starts_no_timer_for_a_wait_that_never_alerts(self):
        self.config("notify:\n  kinds: {question: {alert: false}}\n")
        d, spawned = self.poll_waiting()
        self.assertEqual(spawned, [])

    def test_a_changed_setting_counts_at_the_next_poll(self):
        d = self.worker("A-1", "T-001")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.set("A-1", status="WAITING")
        import tempo_notify
        spawned = []
        with mock.patch.dict(os.environ), mock.patch.dict(tempo_notify._SETTINGS, clear=True), \
                mock.patch.dict(tempo_notify._GOOD, clear=True), \
                mock.patch.object(tempo_notify.tempo_os, "spawn", lambda args, **kw: spawned.append(args)):
            os.environ.pop("TEMPO_NOTIFY", None)
            for alert, timers in (("false", 0), ("true", 1), ("false", 1)):
                self.config(f"notify:\n  kinds: {{question: {{alert: {alert}}}}}\n")
                tempo_fleet.watch_step({}, 0)
                self.assertEqual(len(spawned), timers, f"alert {alert}")

    def test_a_failed_read_at_a_poll_keeps_the_last_settings(self):
        d = self.worker("A-1", "T-001")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.set("A-1", status="WAITING")
        import tempo_notify
        spawned = []
        self.config("notify:\n  kinds: {question: {alert: false}}\n")
        with mock.patch.dict(os.environ), mock.patch.dict(tempo_notify._SETTINGS, clear=True), \
                mock.patch.dict(tempo_notify._GOOD, clear=True), \
                mock.patch.object(tempo_notify.tempo_os, "spawn", lambda args, **kw: spawned.append(args)):
            os.environ.pop("TEMPO_NOTIFY", None)
            tempo_fleet.watch_step({}, 0)
            with mock.patch.object(tempo_notify.tempo_procs, "cfg", side_effect=RuntimeError("config does not parse")):
                tempo_fleet.watch_step({}, 0)
        self.assertEqual(spawned, [])

    def test_wait_that_printed_still_covers(self):
        self.record("A-1", status="WAITING", reason="a question")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "S1"}):
            self.run_watch([], once=True)
            w = tempo_fleet.watch_file()
            self.assertEqual((w["session"], w["repo_id"], w["pid"]),
                             ("S1", tempo_fleet.repo_id(str(self.repo)), None))
            self.assertAlmostEqual(w["handed"], time.time(), delta=30)
            self.run_watch([], max_s=0.000001)  # nothing new: it ends for another reason
            self.assertNotIn("handed", tempo_fleet.watch_file())

    def test_the_command_line(self):
        self.record("A-1", status="WAITING", reason="a question")
        self.record("B-2", status="RUNNING")
        out = self.fleet("status", "--wait")  # fleet-wide, one-shot: returns at the first change
        self.assertEqual([x.split("  ")[:2] for x in out.splitlines()], [["A-1", "WAITING"]])
        out = self.fleet("status", "--watch", "--max", "0.1")  # nothing new: it ends only at --max
        self.assertEqual(out.splitlines(), ["FLEET: the watcher ends after 0.1 s; start it again to keep watching"])
        self.assertIn("takes no KEY", self.fleet("status", "--watch", "A-1", code=1))
        out = self.fleet("status", "--wait", "A-1")  # the per-worker wait still works
        self.assertTrue(out.startswith("A-1  WAITING"), out)


class Tmux(Base):
    def test_tmux_session_is_labelled_answered_and_ended(self):
        put(self.fake / "hc.json", json.dumps({"next": 1, "terms": {}, "sent": [], "down": True}))
        self.fleet("start", "PD-8", "--repo", self.repo, "--lane", "L", "--", "add a thing")
        s = json.loads((self.fake / "tmux.json").read_text())["sessions"]["tempo-fleet-PD-8"]
        self.assertEqual(s["opts"]["@tempo-fleet"], "PD-8")
        self.assertEqual(s["cwd"], str(self.repo))
        self.assertIn("/tempo:feature --auto --no-explain --lane L add a thing", s["argv"])
        d = self.task("PD-8")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.until("PD-8", {"WAITING"})
        self.fleet("answer", "PD-8", "--", "yes")
        sent = json.loads((self.fake / "tmux.json").read_text())["sent"]
        self.assertEqual(sent, [["tempo-fleet-PD-8", "-l", "/tempo:resume T-001 yes"], ["tempo-fleet-PD-8", "Enter"]])
        self.fleet("stop", "PD-8")
        self.assertEqual(json.loads((self.fake / "tmux.json").read_text())["sessions"], {})


class Pause(Base):
    """#258: `pause KEY` parks a worker at its next safe point and keeps its slot; `resume KEY` goes on."""

    def only(self, backend):
        down = backend != "hc"
        put(self.fake / "hc.json", json.dumps({"next": 1, "terms": {}, "sent": [], "down": down}))
        put(self.fake / "tmux.json", json.dumps({"sessions": {}, "sent": [], "absent": backend != "tmux"}))

    def rec_of(self, key="K-1"):
        return tempo_fleet.load(key)

    def session(self, status="done", state="live", **fields):
        """A record on a live hc session of its own, its task running with a next step."""
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": state,
            "status": status, "turn": 3, "screen": ""}}}))
        d = self.task("K-1")
        self.state("set", d, "--next", "build")
        self.record(terminal="t1", runs=[{"start": time.time() - 60}], **fields)
        return d

    def tick(self, key="K-1"):
        return tempo_fleet.tick(tempo_fleet.load(key))

    def sent(self):
        return [x[1] for x in self.hc()["sent"]]

    def status_of(self, d):
        return tempo_state.read(d)["status"]

    def test_pause_writes_the_record_once_and_a_user_pause_takes_over_a_campaigns(self):
        self.record()
        out = self.fleet("pause", "K-1", "--by", "campaign:c1")
        self.assertIn("pause pending", out)
        first = self.rec_of()["pause"]
        self.assertEqual((first["by"], self.rec_of()["status"], self.rec_of()["wake"]), ("campaign:c1", "RUNNING", True))
        self.fleet("pause", "K-1", "--by", "campaign:c2")
        self.assertEqual(self.rec_of()["pause"], first)
        self.fleet("pause", "K-1")
        mine = self.rec_of()["pause"]
        self.assertEqual(mine["by"], "you")
        self.assertNotEqual(mine["at"], first["at"])  # a take-over is another pause
        self.fleet("pause", "K-1", "--by", "campaign:c1")
        self.fleet("pause", "K-1")
        self.assertEqual(self.rec_of()["pause"], mine)

    def test_pause_of_an_unknown_or_ended_worker_changes_nothing(self):
        self.assertIn("no worker NOPE", self.fleet("pause", "NOPE", code=1))
        self.assertIsNone(self.rec_of("NOPE"))
        for status in ("DONE", "FAILED", "ABORTED"):
            self.record(status=status)
            before = tempo_fleet.load("K-1")
            self.assertIn(status, self.fleet("pause", "K-1", code=1))
            self.assertEqual(tempo_fleet.load("K-1"), before)

    def interactive(self, backend):
        self.only(backend)
        self.fleet("start", "K-1", "--repo", self.repo, "--", "add a thing")
        self.until("K-1", {"RUNNING"})  # the launch is recorded: the fake's file is no longer written beside us
        d = self.task("K-1")
        self.state("set", d, "--next", "build")
        self.assertIn("pause pending", self.fleet("pause", "K-1"))
        self.assertIn("PAUSED:", self.state("pause", d))
        if backend == "hc":
            self.set_hc("t1", status="done")
        else:
            s = json.loads((self.fake / "tmux.json").read_text())
            next(iter(s["sessions"].values()))["screen"] = ""
            put(self.fake / "tmux.json", json.dumps(s))
        self.until("K-1", {"PAUSED"})
        out = self.fleet("status", "K-1")
        self.assertIn("K-1  PAUSED", out)
        self.assertNotIn("pause pending", out)
        self.assertEqual(self.status_of(d), "RUNNING")
        out = self.fleet("resume", "K-1")
        self.assertIn("K-1  RUNNING", out)
        self.assertNotIn("pause", self.rec_of())
        if backend == "hc":
            self.assertEqual(self.sent(), ["/tempo:resume T-001"])
            self.assertEqual(self.hc()["terms"]["t1"]["state"], "live")
        else:
            sessions = json.loads((self.fake / "tmux.json").read_text())
            self.assertEqual(sessions["sent"][0][-1], "/tempo:resume T-001")
            self.assertEqual(len(sessions["sessions"]), 1)

    def test_an_hc_worker_is_paused_and_resumed_in_its_session(self):
        self.interactive("hc")

    def test_a_tmux_worker_is_paused_and_resumed_in_its_session(self):
        self.interactive("tmux")

    def test_a_headless_worker_parks_and_resume_starts_a_new_run(self):
        self.only("headless")
        (self.fake / "claude-scenarios.json").write_text(json.dumps(["work", "resume-done"]))
        self.fleet("start", "K-1", "--repo", self.repo, "--", "add a thing")
        self.eventually(lambda: tempo_state.read(self.repo / ".tempo" / "T-001") is not None)
        self.fleet("pause", "K-1")
        self.until("K-1", {"PAUSED"})
        self.assertEqual(self.status_of(self.repo / ".tempo" / "T-001"), "RUNNING")
        time.sleep(0.6)
        self.assertEqual((self.rec_of()["status"], len(self.calls())), ("PAUSED", 1))
        self.fleet("resume", "K-1")
        self.until("K-1", {"DONE"})
        self.assertEqual(self.calls()[1]["msg"], "/tempo:resume T-001")

    def test_resume_of_a_pending_pause_only_withdraws_it(self):
        for status in ("RUNNING", "BLOCKED", "WAITING", "CI-WAIT", "LIMIT", "STARTING", "RELAUNCH", "QUEUED"):
            self.session()
            tempo_fleet.update("K-1", status=status, pause={"at": 1.0, "by": "you"}, supervisor_pid=os.getpid())
            with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    tempo_fleet.main(["resume", "K-1"])
            self.assertIn("withdrawn", out.getvalue(), status)
            self.assertEqual((self.rec_of()["status"], self.rec_of().get("pause"), self.sent()), (status, None, []))
            shutil.rmtree(self.repo / ".tempo")

    def resume(self, *args):
        """`resume` in this process, with no supervisor: (what it printed, the keys it started one for)."""
        out, started = io.StringIO(), []
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: started.append(key)), contextlib.redirect_stdout(out):
            tempo_fleet.main(["resume", "K-1", *args])
        return out.getvalue(), started

    def test_resume_by_an_owner_leaves_anothers_pause_and_sends_nothing(self):
        yours = {"at": 1.0, "by": "you"}
        for fields in ({"status": "RUNNING", "pause": yours}, {"status": "PAUSED", "pause": yours},
                       {"status": "STALLED", "pause": yours},
                       {"status": "PAUSED", "paused_from": "QUEUED", "pause": yours},
                       {"status": "RUNNING"}, {"status": "PAUSED"}, {"status": "DONE"}):
            self.session(**fields)
            before = self.rec_of()
            out, started = self.resume("--by", "campaign:c1")
            self.assertIn("nothing sent", out, fields)
            self.assertEqual((self.rec_of(), self.sent(), started), (before, [], []), fields)
            shutil.rmtree(self.repo / ".tempo")

    def test_resume_by_the_owner_lifts_its_pause_and_takes_no_words(self):
        self.session()
        tempo_fleet.update("K-1", status="PAUSED", pause={"at": 1.0, "by": "campaign:c1"})
        self.assertIn("takes no words", self.fleet("resume", "K-1", "--by", "campaign:c1", "--", "hi", code=1))
        self.resume("--by", "campaign:c1")
        self.assertEqual((self.rec_of().get("pause"), self.sent()), (None, ["/tempo:resume T-001"]))

    def test_resume_without_an_owner_lifts_any_pause(self):
        for by in ("you", "campaign:c1"):
            self.session()
            tempo_fleet.update("K-1", status="PAUSED", pause={"at": 1.0, "by": by})
            self.resume()
            self.assertEqual((self.rec_of().get("pause"), self.sent()), (None, ["/tempo:resume T-001"]), by)
            shutil.rmtree(self.repo / ".tempo")

    def test_a_take_over_while_the_resume_is_sent_stays_on_the_record(self):
        for extra in (("--by", "campaign:c1"), ()):
            self.session()
            tempo_fleet.update("K-1", status="PAUSED", pause={"at": 1.0, "by": "campaign:c1"})
            backend = type(tempo_fleet.backend_of(self.rec_of()))
            real = backend.send

            def send(b, rec, message):
                real(b, rec, message)
                with contextlib.redirect_stdout(io.StringIO()):
                    tempo_fleet.main(["pause", "K-1"])

            with mock.patch.object(backend, "send", send):
                self.resume(*extra)
            self.assertEqual((self.sent(), self.rec_of()["pause"]["by"]), (["/tempo:resume T-001"], "you"), extra)
            shutil.rmtree(self.repo / ".tempo")

    def answered_then_parks_again(self, d, before):
        """A parked worker was answered (`before` sends so far): its resumed session clears the mark, parks again for
        the same pause, and one `resume` then wakes it once."""
        out = self.state("pause", d, "--clear")
        self.assertIn("PAUSE:", out)
        self.assertEqual(self.rec_of()["pause"]["by"], "campaign:c1")
        self.assertIn("PAUSED:", self.state("pause", d))
        self.set_hc("t1", status="done")
        self.tick()
        self.assertEqual((self.rec_of()["status"], len(self.sent())), ("PAUSED", before))
        self.resume("--by", "campaign:c1")
        self.tick()
        self.assertEqual(self.sent()[before:], ["/tempo:resume T-001"])

    def answer(self, words):
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["answer", "K-1", "--", words])

    def test_an_answer_to_a_parked_worker_waiting_on_a_childs_question_keeps_the_pause(self):
        d = self.session()
        api = self.tmp / "api" / ".tempo" / "T-001"
        self.state("init", api, "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", "--parent", d)
        self.state("child", d, "api", "--folder", api)
        parent = tempo_state.read(d)  # only a workspace parent asks its child's question
        state_seed.seed_task(d.parent, d.name, {**parent, "flow": "WORKSPACE"})
        (api / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", api, "esc-1.md")
        self.fleet("pause", "K-1", "--by", "campaign:c1")
        self.state("pause", d)
        self.set_hc("t1", status="done")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "WAITING")
        self.answer("yes")
        self.state("wait", api, "--clear")
        self.answered_then_parks_again(d, 1)

    def test_an_answer_to_a_running_worker_that_parked_before_the_supervisor_looked_keeps_the_pause(self):
        d = self.session(status="working")
        self.fleet("pause", "K-1", "--by", "campaign:c1")
        self.state("pause", d)
        self.answer("also this")
        self.answered_then_parks_again(d, 1)

    # ---- the messages on their way: every `/tempo:resume` the fleet sends is followed by one `--clear`
    def due(self):
        return self.rec_of().get("wakes_due", 0)

    def clear(self, d):
        return self.state("pause", d, "--clear")

    def park(self, d):
        self.assertIn("PAUSED:", self.state("pause", d))

    def busy(self, paused=True):
        d = self.session(status="working")
        if paused:
            self.fleet("pause", "K-1", "--by", "campaign:c1")
        return d

    def read_and_kept(self, d, left=0):
        """The waiting message starts: it clears, the pause stays and the worker is told so."""
        out = self.clear(d)
        self.assertIn("resume K-1", out)
        self.assertIn("PAUSE:", out)
        self.assertEqual((self.due(), self.rec_of()["pause"]["by"]), (left, "campaign:c1"))

    def parks_and_one_resume_wakes_it(self, d):
        self.park(d)
        self.set_hc("t1", status="done")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "PAUSED")
        sent = len(self.sent())
        self.resume("--by", "campaign:c1")
        self.tick()
        self.assertEqual(self.sent()[sent:], ["/tempo:resume T-001"])
        self.assertNotIn("pause", self.rec_of())

    def test_an_answer_sent_before_the_park_keeps_the_pause(self):
        for polled in (False, True):
            d = self.busy()
            self.answer("use option b")
            self.assertEqual(self.due(), 1)
            self.park(d)
            if polled:
                self.set_hc("t1", status="done")
                self.tick()
                self.assertEqual(self.rec_of()["status"], "PAUSED")
            self.read_and_kept(d)
            self.set_hc("t1", status="working")
            self.parks_and_one_resume_wakes_it(d)
            shutil.rmtree(self.repo / ".tempo")

    def test_an_answer_sent_after_the_park_keeps_the_pause(self):
        d = self.busy()
        self.park(d)
        self.answer("use option b")
        self.assertEqual(self.due(), 1)
        self.read_and_kept(d)

    def test_an_answer_sent_before_the_pause_keeps_it(self):
        d = self.busy(paused=False)
        self.answer("use option b")
        self.fleet("pause", "K-1", "--by", "campaign:c1")
        self.park(d)
        self.read_and_kept(d)
        self.parks_and_one_resume_wakes_it(d)

    def test_two_answers_waiting_are_each_counted(self):
        d = self.busy()
        self.answer("one")
        self.answer("two")
        self.assertEqual(self.due(), 2)
        self.park(d)
        self.read_and_kept(d, left=1)
        self.park(d)
        self.read_and_kept(d)
        self.parks_and_one_resume_wakes_it(d)

    def test_once_every_message_is_read_a_resume_by_hand_lifts_the_pause(self):
        d = self.busy(paused=False)
        self.answer("use option b")
        self.assertNotIn("resume K-1", self.clear(d))  # read with no pause: nothing to say
        self.assertEqual(self.due(), 0)
        self.fleet("pause", "K-1", "--by", "campaign:c1")
        self.park(d)
        self.assertNotIn("PAUSE:", self.clear(d))
        self.assertNotIn("pause", self.rec_of())

    def test_a_resume_that_only_withdraws_counts_nothing(self):
        d = self.busy()
        self.answer("use option b")
        self.resume()
        self.assertEqual((self.due(), self.rec_of().get("pause")), (1, None))
        self.assertNotIn("PAUSE:", self.clear(d))
        self.assertEqual(self.due(), 0)

    def test_a_new_pause_stays_while_words_of_a_resume_wait(self):
        d = self.busy()
        self.resume("--", "go on")
        self.assertEqual((self.due(), self.rec_of().get("pause")), (1, None))
        self.fleet("pause", "K-1", "--by", "campaign:c1")
        self.park(d)
        self.read_and_kept(d)

    def test_a_relaunch_counts_only_its_own_message(self):
        d = self.busy(paused=False)
        self.answer("use option b")
        self.set_hc("t1", state="finished")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "STALLED")
        self.resume()
        self.assertEqual((self.rec_of()["status"], self.due()), ("RELAUNCH", 1))
        self.clear(d)
        self.assertEqual(self.due(), 0)

    def test_the_count_outlives_a_supervisor_and_repair(self):
        self.busy()
        self.answer("use option b")
        tempo_fleet.update("K-1", supervisor_pid=999999)
        self.fleet("repair")
        self.eventually(lambda: self.rec_of().get("supervisor_pid") != 999999)
        self.assertEqual(self.due(), 1)

    def test_a_headless_relaunch_sets_the_count_to_one(self):
        self.session()
        tempo_fleet.update("K-1", backend="headless", status="PAUSED", wakes_due=3, pause={"at": 1.0, "by": "you"},
                           task="T-001", task_dir=str(self.repo / ".tempo" / "T-001"))
        self.resume()
        self.assertEqual((self.rec_of()["status"], self.due()), ("RELAUNCH", 1))

    def test_words_before_the_task_exists_are_not_counted(self):
        self.session()
        shutil.rmtree(self.repo / ".tempo")
        tempo_fleet.update("K-1", status="STALLED")
        self.resume("--", "go on")
        self.assertEqual((self.sent(), self.due()), (["go on"], 0))

    def test_an_ended_record_has_no_count(self):
        self.record(wakes_due=2)
        tempo_fleet.update("K-1", status="DONE")
        self.assertNotIn("wakes_due", self.rec_of())

    def test_a_headless_run_that_ends_inside_an_update_stalls_or_parks(self):
        p = tempo_fleet.log_path("K-1", "jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"type": "result", "is_error": False}) + "\n")
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7",
                   "--next", "CI-WAIT: updating PR 7")
        for pause, want in ((None, "STALLED"), ({"at": 1.0, "by": "you"}, "PAUSED")):
            self.record(backend="headless", status="RUNNING", runs=[{"start": time.time() - 60}], log_offset=0,
                        pid=None, pause=pause)
            self.tick()
            self.assertEqual(self.rec_of()["status"], want)

    def taken_over_after_lock(self, n, args, fields):
        """`resume K-1 *args` with your `pause K-1` landing right after its n-th read or write of the record. Whether it
        made that many."""
        self.session()
        tempo_fleet.update("K-1", pause={"at": 1.0, "by": "campaign:c1"}, supervisor_pid=os.getpid(), **fields)
        seen = []

        def hooked(real):
            def call(*a, **k):
                got = real(*a, **k)
                seen.append(1)
                if len(seen) == n:
                    with contextlib.redirect_stdout(io.StringIO()):
                        tempo_fleet.main(["pause", "K-1"])
                return got
            return call

        with mock.patch.object(tempo_fleet, "load", hooked(tempo_fleet.load)), \
                mock.patch.object(tempo_fleet, "_change", hooked(tempo_fleet._change)):
            self.resume(*args)
        return len(seen) >= n

    def test_a_take_over_at_any_point_of_an_owners_resume_keeps_your_pause(self):
        for fields in ({"status": "RUNNING"}, {"status": "PAUSED", "paused_from": "QUEUED"}, {"status": "PAUSED"},
                       {"status": "STALLED"}):
            n = 1
            while self.taken_over_after_lock(n, ("--by", "campaign:c1"), fields):
                rec = self.rec_of()
                self.assertEqual((rec.get("pause") or {}).get("by"), "you", (n, fields))
                if n == 1:
                    self.assertEqual((rec["status"], self.sent()), (fields["status"], []), fields)
                shutil.rmtree(self.repo / ".tempo")
                n += 1
            shutil.rmtree(self.repo / ".tempo")

    def test_a_resume_with_words_sends_them_and_leaves_a_newer_pause(self):
        self.taken_over_after_lock(1, ("--", "go on"), {"status": "PAUSED"})
        self.assertEqual((self.sent(), self.rec_of()["pause"]["by"]), (["/tempo:resume T-001 go on"], "you"))

    def test_a_retry_note_lifts_no_pause(self):
        self.session()
        tempo_fleet.update("K-1", status="PAUSED", pause={"at": 1.0, "by": "you"})
        self.resume("--", "retry: try that again")
        self.assertEqual((self.sent(), self.rec_of()["pause"]),
                         (["/tempo:resume T-001 retry: try that again"], {"at": 1.0, "by": "you"}))

    def test_answer_on_a_running_worker_keeps_the_pause_and_resume_with_words_clears_it(self):
        self.session(status="working", pause={"at": 1.0, "by": "you"}, supervisor_pid=None)
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["answer", "K-1", "--", "also this"])
            self.assertEqual(self.rec_of()["pause"], {"at": 1.0, "by": "you"})
            tempo_fleet.main(["resume", "K-1", "--", "go on"])
        self.assertNotIn("pause", self.rec_of())
        self.assertEqual(self.sent(), ["/tempo:resume T-001 also this", "/tempo:resume T-001 go on"])

    def test_a_resume_that_cannot_be_sent_leaves_the_worker_paused(self):
        self.session()
        tempo_fleet.update("K-1", status="PAUSED", pause={"at": 1.0, "by": "you"})
        s = self.hc()
        s["flaky"] = True
        put(self.fake / "hc.json", json.dumps(s))
        self.fleet("resume", "K-1", code=1)
        self.assertEqual((self.rec_of()["status"], self.rec_of()["pause"]["by"]), ("PAUSED", "you"))

    def test_a_paused_worker_counts_one_slot_whatever_its_supervisor(self):
        for pid in (None, 999999, os.getpid()):
            self.record("K-2", status="PAUSED", supervisor_pid=pid, pause={"at": 1.0, "by": "you"})
            me = self.record("K-3", status="QUEUED", cap=1)
            self.assertEqual(tempo_fleet.slot_wait(me), "slot: 1 of 1 tasks running (K-2), repo limit", pid)

    def test_a_queued_or_relaunching_worker_parks_and_goes_back_to_that_status(self):
        for status in ("QUEUED", "RELAUNCH"):
            self.record(status=status, pending="the words", pause={"at": 1.0, "by": "you"}, terminal=None)
            self.tick()
            r = self.rec_of()
            self.assertEqual((r["status"], r["paused_from"], r["pending"]), ("PAUSED", status, "the words"))
            self.assertIn("takes no words", self.fleet("resume", "K-1", "--", "hi", code=1))
            with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                    contextlib.redirect_stdout(io.StringIO()):
                tempo_fleet.main(["resume", "K-1"])
            r = self.rec_of()
            self.assertEqual((r["status"], r.get("pause"), r.get("paused_from"), r["pending"]),
                             (status, None, None, "the words"))

    def test_a_limit_worker_parks_at_its_reset_not_before(self):
        self.session(status="done")
        tempo_fleet.update("K-1", status="LIMIT", limit_until=time.time() + 3600, pause={"at": 1.0, "by": "you"})
        self.tick()
        self.assertEqual(self.rec_of()["status"], "LIMIT")
        tempo_fleet.update("K-1", limit_until=time.time() - 1)
        self.tick()
        self.assertEqual((self.rec_of()["status"], self.sent()), ("PAUSED", []))

    def test_a_pause_parks_a_session_that_ended_without_parking(self):
        self.session(state="finished", pause={"at": 1.0, "by": "you"})
        self.tick()
        self.assertEqual(self.rec_of()["status"], "PAUSED")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "PAUSED")

    def test_an_idle_session_that_did_not_park_keeps_the_stall(self):
        self.session(pause={"at": 1.0, "by": "you"}, fleet={**tempo_fleet.DEFAULTS, "stall_minutes": 0})
        time.sleep(0.05)
        self.tick()
        self.assertEqual(self.rec_of()["status"], "STALLED")

    # ---- the races
    def test_withdrawn_after_the_task_parked_the_supervisor_wakes_it_once(self):
        d = self.session()
        self.fleet("pause", "K-1")
        self.state("pause", d)
        tempo_fleet.update("K-1", pause=None)
        self.tick()
        self.tick()  # the session is idle for a moment before its first command
        self.assertEqual(self.sent(), ["/tempo:resume T-001"])
        self.set_hc("t1", status="done")
        self.tick()
        self.assertEqual(self.sent(), ["/tempo:resume T-001"])

    def test_paused_again_before_the_supervisor_looked_stays_paused(self):
        d = self.session()
        self.fleet("pause", "K-1")
        self.state("pause", d)
        tempo_fleet.update("K-1", pause=None)
        self.fleet("pause", "K-1")
        self.tick()
        self.assertEqual((self.rec_of()["status"], self.sent()), ("PAUSED", []))
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["resume", "K-1"])
        self.assertEqual(self.sent(), ["/tempo:resume T-001"])

    def test_paused_again_before_the_worker_cleared_it_parks_again(self):
        d = self.session()
        self.fleet("pause", "K-1")
        self.state("pause", d)
        self.tick()
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["resume", "K-1"])
        self.fleet("pause", "K-1")
        out = self.state("pause", d, "--clear", fleet="K-1")
        self.assertIn("PAUSE:", out)
        self.state("pause", d)
        self.set_hc("t1", status="done")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "PAUSED")

    def test_a_hand_resume_goes_on_in_the_session_and_stalls_a_headless_one(self):
        d = self.session(status="working")
        tempo_fleet.update("K-1", status="PAUSED")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "RUNNING")
        self.record(backend="headless", status="PAUSED", task_dir=str(d), task="T-001")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "STALLED")
        self.assertIn("outside the fleet", self.rec_of()["reason"])

    def test_a_paused_worker_whose_task_ended_is_finished(self):
        d = self.session()
        tempo_fleet.update("K-1", status="PAUSED", pause={"at": 1.0, "by": "you"})
        self.state("set", d, "--status", "ABORTED")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "ABORTED")
        self.assertNotIn("pause", self.rec_of())

    def test_a_relaunch_from_paused_no_longer_says_paused(self):
        self.record(backend="headless", status="PAUSED", reason="paused by you", pause={"at": 1.0, "by": "you"})
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["resume", "K-1"])
        self.assertEqual((self.rec_of()["status"], self.rec_of()["reason"]), ("RELAUNCH", None))

    def test_a_step_that_loaded_the_record_before_a_resume_woke_it_sends_nothing_more(self):
        d = self.session()
        self.fleet("pause", "K-1")
        self.state("pause", d)
        stale = tempo_fleet.load("K-1")
        tempo_fleet.update("K-1", pause=None, woke_pause=tempo_state.read(d)["paused"]["pause"],
                           status="WAITING")
        tempo_fleet.park_or_wake(stale, tempo_fleet.task_state(stale))
        self.assertEqual(self.sent(), [])

    def test_a_paused_from_worker_cleared_by_hand_still_goes_back(self):
        self.record(status="PAUSED", paused_from="QUEUED", terminal=None)
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["resume", "K-1"])
        self.assertEqual((self.rec_of()["status"], self.rec_of().get("paused_from")), ("QUEUED", None))

    def test_stop_ends_a_paused_worker(self):
        self.record(status="PAUSED", pause={"at": 1.0, "by": "you"}, terminal=None)
        self.fleet("stop", "K-1")
        self.assertEqual(self.rec_of()["status"], "ABORTED")
        self.assertNotIn("pause", self.rec_of())

    def test_repair_keeps_the_pause(self):
        d = self.session(state="finished", pause={"at": 1.0, "by": "you"}, supervisor_pid=999999)
        self.fleet("repair")
        self.until("K-1", {"PAUSED"})
        self.assertEqual(self.status_of(d), "RUNNING")

    def test_an_answer_is_delivered_to_a_waiting_worker_and_the_pause_stays(self):
        d = self.session()
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.tick()
        self.assertEqual(self.rec_of()["status"], "WAITING")
        self.fleet("pause", "K-1")
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: None), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.main(["answer", "K-1", "--", "take a"])
        self.assertEqual(self.sent(), ["/tempo:resume T-001 take a"])
        self.assertEqual(self.rec_of()["pause"]["by"], "you")

    def test_a_red_verdict_at_ci_wait_starts_no_run_until_resume(self):
        self.only("headless")
        url = "https://github.com/o/r/pull/7"
        gh = self.fake / "gh.json"
        gh.write_text(json.dumps({"prs": {"7": {"state": "OPEN", "checks": ["pending"]}}}))
        (self.fake / "claude-scenarios.json").write_text(json.dumps(["ci", "resume-done"]))
        self.fleet("start", "K-1", "--repo", self.repo, "--", "add a thing")
        self.until("K-1", {"CI-WAIT"})
        self.fleet("pause", "K-1")
        gh.write_text(json.dumps({"prs": {"7": {"state": "OPEN", "checks": ["fail"]}}}))
        self.until("K-1", {"PAUSED"}, timeout=60)
        time.sleep(0.6)
        self.assertEqual(len(self.calls()), 1)
        gh.unlink()
        self.fleet("resume", "K-1")
        self.until("K-1", {"DONE"}, timeout=60)


class PrStatus(Base):
    """#188: status KEY and status --wait give each PR's state and a one-word CI verdict, so the caller never runs gh."""

    def gh(self, **fields):
        (self.fake / "gh.json").write_text(json.dumps(fields))

    def gh_calls(self):
        p = self.fake / "gh-calls.txt"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def done(self, *prs, key="K-1"):
        d = self.task(key)
        for u in prs:
            self.state("set", d, "--pr", u)
        self.state("set", d, "--stage", "DONE")
        self.record(key=key, status="DONE", task="T-001", task_dir=str(d))
        return d

    def test_the_done_line_of_wait_is_followed_by_the_prs_state_and_ci(self):
        u = "https://github.com/o/r/pull/7"
        self.gh(prs={u: {"state": "MERGED"}})
        self.done(u)
        lines = self.fleet("status", "--wait", "K-1").splitlines()
        self.assertTrue(lines[0].startswith("K-1  DONE  T-001"), lines)
        self.assertIn(u, lines[0])  # the worker's line keeps its format
        self.assertEqual(lines[1], f"  PR: {u}  state MERGED  ci -")
        self.assertEqual([c[:3] for c in self.gh_calls()], [["pr", "view", u]])  # a merged PR's checks are not read

    def test_an_open_prs_checks_give_one_word(self):
        urls = {w: f"https://github.com/o/r/pull/{i}" for i, w in enumerate(("green", "pending", "red", "none", "mixed"))}
        self.gh(prs={urls["green"]: {"state": "OPEN", "checks": ["pass", "skipping"]},
                     urls["pending"]: {"state": "OPEN", "checks": ["pass", "pending"]},
                     urls["red"]: {"state": "OPEN", "checks": ["pass", "fail"]},
                     urls["none"]: {"state": "OPEN", "checks": None},
                     urls["mixed"]: {"state": "OPEN", "checks": ["cancel", "pending"]}})
        got = {w: tempo_fleet.pr_look(u)["ci"] for w, u in urls.items()}
        self.assertEqual(got, {"green": "green", "pending": "pending", "red": "red", "none": "none", "mixed": "red"})
        self.assertEqual(tempo_fleet.pr_look(urls["green"])["state"], "OPEN")

    def test_a_workspace_task_gives_one_line_per_pr(self):
        ws = self.tmp / "ws"
        p = ws / ".tempo" / "W-1"
        kids = {}
        for name, n in (("lib", 5), ("app", 6)):
            c = self.tmp / name / ".tempo" / "W-1"
            c.mkdir(parents=True)
            state_seed.seed_task(c.parent, c.name, {"task": "W-1", "flow": "FEATURE", "stage": "DONE",
                                                      "pr": f"https://github.com/o/{name}/pull/{n}", "prs": []})
            kids[name] = {"folder": str(c)}
        p.mkdir(parents=True)
        state_seed.seed_task(p.parent, p.name, {"task": "W-1", "flow": "WORKSPACE", "stage": "DONE", "fleet": "WS",
                                                  "prs": [], "children": kids})
        self.gh(prs={"https://github.com/o/lib/pull/5": {"state": "MERGED"},
                     "https://github.com/o/app/pull/6": {"state": "OPEN", "checks": ["pending"]}})
        self.record(key="WS", status="DONE", repo=str(ws), cwd=str(ws), task="W-1", task_dir=str(p))
        os.chdir(ws)  # the control words reach the workers of the folder they run from (#269)
        lines = self.fleet("status", "--wait", "WS").splitlines()
        self.assertEqual(lines[1:], ["  PR: https://github.com/o/lib/pull/5  state MERGED  ci -",
                                     "  PR: https://github.com/o/app/pull/6  state OPEN  ci pending"])
        data = json.loads(self.fleet("status", "WS", "--json"))
        self.assertEqual(data["pr_status"], [
            {"url": "https://github.com/o/lib/pull/5", "state": "MERGED", "ci": "-"},
            {"url": "https://github.com/o/app/pull/6", "state": "OPEN", "ci": "pending"}])
        self.assertIn("  PR: https://github.com/o/app/pull/6  state OPEN  ci pending", self.fleet("status", "WS"))

    def test_the_status_list_gives_each_record_the_tasks_next_line_with_no_gh_call(self):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--next", "CI-WAIT: green, waiting on merge")
        self.record(key="K-1", status="RUNNING", task="T-001", task_dir=str(d))
        self.record(key="K-2", status="RUNNING", cwd="", task=None, task_dir=None)
        self.gh(down=True)
        got = {r["key"]: r for r in json.loads(self.fleet("status", "--json"))}
        self.assertEqual(got["K-1"]["task_next"], "CI-WAIT: green, waiting on merge")
        self.assertIsNone(got["K-2"]["task_next"])
        self.assertIn("task_next", got["K-2"])
        self.assertNotIn("pr_status", got["K-1"])

    def test_a_task_with_several_prs_of_its_own_lists_each(self):
        a, b = "https://github.com/o/r/pull/7", "https://github.com/o/r/pull/8"
        st = {"pr": a, "prs": [{"url": a}, {"url": b}]}
        self.assertEqual(tempo_fleet.prs_all(st), [a, b])

    def test_gh_failing_gives_a_question_mark_and_status_still_works(self):
        u = "https://github.com/o/r/pull/7"
        self.gh(down=True)
        self.done(u)
        lines = self.fleet("status", "--wait", "K-1").splitlines()
        self.assertTrue(lines[0].startswith("K-1  DONE"))
        self.assertEqual(lines[1], f"  PR: {u}  state ?  ci ?")
        self.assertEqual(json.loads(self.fleet("status", "K-1", "--json"))["pr_status"],
                         [{"url": u, "state": "?", "ci": "?"}])

    def test_a_checks_call_that_fails_is_unknown_not_no_ci(self):
        u = "https://github.com/o/r/pull/7"
        for err in ("HTTP 401: Bad credentials (https://api.github.com/graphql)", "HTTP 502: Bad Gateway",
                    "API rate limit exceeded"):
            self.gh(prs={u: {"state": "OPEN", "checks_error": err}})
            self.assertEqual(tempo_fleet.pr_look(u), {"url": u, "state": "OPEN", "ci": "?"}, err)

    def test_a_waiting_worker_shows_the_question_before_its_prs(self):
        u = "https://github.com/o/r/pull/7"
        self.gh(prs={u: {"state": "OPEN", "checks": ["pass"]}})
        d = self.task("K-1")
        self.state("set", d, "--pr", u)
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.record(status="WAITING", task="T-001", task_dir=str(d))
        lines = self.fleet("status", "--wait", "K-1").splitlines()
        self.assertTrue(lines[0].startswith("K-1  WAITING  T-001"), lines)
        self.assertTrue(lines[1].startswith("TEMPO WAITING: T-001"), lines)  # the line you act on stays second
        self.assertEqual(lines[2:], [f"  PR: {u}  state OPEN  ci green"])

    def test_status_key_json_gives_the_waiting_line(self):
        # the campaign reads a node's question from it, without parsing the text status
        u = "https://github.com/o/r/pull/7"
        self.gh(prs={u: {"state": "OPEN", "checks": ["pass"]}})
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.record(status="WAITING", task="T-001", task_dir=str(d))
        data = json.loads(self.fleet("status", "K-1", "--json"))
        self.assertEqual(data["waiting_line"], f"TEMPO WAITING: T-001 {data['task_state']['stage']} {(d / 'esc-1.md').as_posix()}")
        self.record(key="K-2", status="RUNNING")
        self.assertIsNone(json.loads(self.fleet("status", "K-2", "--json"))["waiting_line"])

    def test_a_slow_gh_times_out(self):
        self.gh(sleep=5, prs={})
        with mock.patch.object(tempo_fleet, "GH_TIMEOUT", 0.5):
            t = time.time()
            got = tempo_fleet.pr_status({"pr": "https://github.com/o/r/pull/7", "prs": [{"url": "https://github.com/o/r/pull/8"}]})
            self.assertLess(time.time() - t, 3)  # in parallel, each call cut at the timeout
        self.assertEqual([(x["state"], x["ci"]) for x in got], [("?", "?"), ("?", "?")])

    def test_no_gh_on_path_gives_a_question_mark_without_a_call(self):
        with mock.patch.object(tempo_fleet.tempo_os.shutil, "which", return_value=None):
            self.assertEqual(tempo_fleet.pr_look("https://github.com/o/r/pull/7"),
                             {"url": "https://github.com/o/r/pull/7", "state": "?", "ci": "?"})
        self.assertEqual(self.gh_calls(), [])

    def test_the_pr_line_shows_a_conflict_behind_and_a_changes_request(self):
        # #239, #221: `ci green` alone read as "waiting on merge"; the line must name what blocks the merge
        a, b = "https://github.com/o/r/pull/7", "https://github.com/o/r/pull/8"
        self.gh(prs={a: {"state": "OPEN", "checks": ["pass"], "view": {"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY",
                                                                        "reviewDecision": "CHANGES_REQUESTED"}},
                     b: {"state": "OPEN", "checks": ["pass"], "view": {"mergeable": "MERGEABLE", "mergeStateStatus": "BEHIND",
                                                                        "reviewDecision": "REVIEW_REQUIRED"}}})
        self.done(a, key="K-1")
        d = self.task("K-2", tid="T-002")
        self.state("set", d, "--pr", b)
        self.record(key="K-2", status="DONE", task="T-002", task_dir=str(d))
        line = self.fleet("status", "--wait", "K-1").splitlines()[1]
        self.assertTrue(line.startswith(f"  PR: {a}  state OPEN  ci green"), line)  # the prefix readers parse stays
        self.assertIn("conflicts", line)
        self.assertIn("review changes-requested", line)
        line = self.fleet("status", "--wait", "K-2").splitlines()[1]
        self.assertTrue(line.startswith(f"  PR: {b}  state OPEN  ci green"), line)
        self.assertIn("behind", line)
        look = json.loads(self.fleet("status", "K-1", "--json"))["pr_status"][0]
        self.assertIn("conflict", json.dumps(look).lower())
        self.assertIn("changes", json.dumps(look).lower())
        self.assertIn("behind", json.dumps(json.loads(self.fleet("status", "K-2", "--json"))["pr_status"][0]).lower())

    def test_no_pr_no_gh_call(self):
        self.done()
        lines = self.fleet("status", "--wait", "K-1").splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(json.loads(self.fleet("status", "K-1", "--json"))["pr_status"], [])
        self.assertEqual(self.gh_calls(), [])


class Wiring(Base):
    def test_state_init_records_the_fleet_key(self):
        d = self.task("PD-9")
        self.assertEqual(tempo_state.read(d)["fleet"], "PD-9")
        d2 = self.repo / ".tempo" / "T-002"
        self.state("init", d2, "--task", "T-002", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc")
        self.assertNotIn("fleet", tempo_state.read(d2))

    def test_the_spawn_guard_lets_the_fleet_notifier_run_in_the_background(self):
        task = self.tmp / "other" / ".tempo" / "T-001"
        task.mkdir(parents=True)
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], {**self.env, "TEMPO_OWNER": "4242"})

        def hook(cmd):
            r = subprocess.run([PY, str(PLUGIN / "hooks" / "guard_spawn.py")], capture_output=True, text=True,
                               input=json.dumps({"tool_input": {"command": cmd, "run_in_background": True}}),
                               env={**self.env, "TEMPO_OWNER": "4242"})
            return r.stdout
        self.assertEqual(hook(f"python3 {SCRIPTS}/tempo_fleet.py status --wait PD-1"), "")
        self.assertEqual(hook(f"python3 '{SCRIPTS}/tempo_fleet.py' status --wait PD-1"), "")
        self.assertEqual(hook(f"python3 {SCRIPTS}/tempo_fleet.py status --wait"), "")  # #200: the fleet-wide one
        self.assertEqual(hook(f"python3 {SCRIPTS}/tempo_fleet.py status --watch"), "")
        # only when the notifier is the whole command: a server started next to it is still caught
        self.assertIn("deny", hook(f"npm run dev & python3 {SCRIPTS}/tempo_fleet.py status"))
        self.assertIn("deny", hook(f"python3 {SCRIPTS}/tempo_fleet.py status; sleep 999"))
        self.assertIn("deny", hook("sleep 999"))
        # a quoted interpreter path with parentheses passes; unquoted parentheses and $( stay refused
        quoted = f"'C:/Program Files (x86)/Python/python.exe' {SCRIPTS}/tempo_fleet.py status --watch"
        self.assertEqual(hook(quoted), "")
        self.assertEqual(hook(quoted.replace("'", '"')), "")
        self.assertIn("deny", hook(f"(python3) {SCRIPTS}/tempo_fleet.py status --watch"))
        self.assertIn("deny", hook(f'"$(sleep 999)" {SCRIPTS}/tempo_fleet.py status --watch'))

    def test_fleet_command_and_config_are_wired(self):
        cmd = (PLUGIN / "commands" / "fleet.md").read_text()
        for want in ("tempo_fleet.py", "--wait", "NEEDS-JORGE", "--explain", "bypassPermissions", "answer"):
            self.assertIn(want, cmd)
        # #200: one fleet watcher, streamed by the Monitor tool, not a notifier per worker re-armed after each answer
        self.assertIn("`<fleet> status --watch`", cmd)
        self.assertIn("Monitor tool", cmd)
        self.assertNotIn("arms the worker's notifier again", cmd)
        # #187: the fleet session loads only the rubric, not the whole stage machine, and names its own paths
        self.assertNotIn("Load the TEMPO `orchestrator` skill", cmd)
        self.assertIn("Load the TEMPO `triage-rubric` skill", cmd)
        self.assertIn("/../orchestrator", cmd)
        orch = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text()
        # fleet step 1 copies orchestrator 0.7, 0.22 and 0.5.1: each definition must match word for word
        cfg = re.search(r"^0\.7 Config script: `<cfg>` is (`[^`]+`) when `uv` is on PATH, else (`[^`]+`)", orch, re.M)
        fleet = re.search(r"^0\.22 Fleet script: `<fleet>` is (`[^`]+`)", orch, re.M)
        self.assertTrue(cfg and fleet, "orchestrator 0.7 or 0.22 changed shape: update fleet step 1 and this test")
        self.assertIn(f"`<cfg>` is {cfg[1]} when `uv` is on PATH, else {cfg[2]}", cmd)
        self.assertIn(f"`<fleet>` is {fleet[1]}", cmd)
        # every definition through python3 says what to run when that is missing or is only the Store alias
        words = "(with `python` in place of `python3` when `python3` is missing or is only the Microsoft Store alias)"
        campaign = (PLUGIN / "commands" / "campaign.md").read_text()
        for name, text, pattern, count in (("fleet.md", cmd, r"`<(?:cfg|fleet)>` is .*?else `python3 [^`]+`", 2),
                                           ("campaign.md", campaign,
                                            r"`<(?:cfg|fleet|campaign)>` is .*?else `python3 [^`]+`", 3),
                                           ("SKILL.md", orch,
                                            r"(?m)^0\.(?:7|22|23) .*?else `python3 [^`]+`", 3)):
            found = list(re.finditer(pattern, text))
            self.assertEqual(len(found), count, name)
            for m in found:
                self.assertTrue(text[m.end():].startswith(" " + words), f"{name}: {m[0][:30]}")
        rule = "Never keep one in a shell variable"
        self.assertRegex(orch, r"(?m)^0\.5\.1 .*" + rule)
        self.assertIn(rule, cmd)
        self.assertIn("guard_spawn.py", cmd)
        self.assertIn("0.22 Fleet script", orch)
        self.assertIn("TEMPO_FLEET_CI", orch)
        self.assertIn("ci-verdict:", (PLUGIN / "commands" / "resume.md").read_text())
        schema = json.loads((PLUGIN / "skills" / "config" / "schema" / "tempo-config.schema.json").read_text())
        self.assertEqual(sorted(schema["$defs"]["fleet"]["properties"]), sorted(tempo_fleet.DEFAULTS))
        self.assertIn("max_parallel_tasks", schema["$defs"]["limits"]["properties"])


class Unreadable(Base):
    """#253: a record that exists but cannot be opened is retried, and then named: never taken as gone."""

    def refuse(self, name, times):
        """Path.read_text refuses `name` `times` times (None: always)."""
        real, seen = Path.read_text, []

        def read_text(path, *a, **k):
            if path.name == name and (times is None or len(seen) < times):
                seen.append(1)
                raise PermissionError(13, "Access is denied", str(path))
            return real(path, *a, **k)
        return mock.patch.object(Path, "read_text", read_text)

    def status(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tempo_fleet.main(["status", "--json"])
        return code, out.getvalue(), err.getvalue()

    def test_status_retries_a_record_it_cannot_open_and_names_one_it_never_can(self):
        self.record("K-1", status="DONE")
        code, out, err = self.status()
        self.assertEqual((code, [r["key"] for r in json.loads(out)]), (0, ["K-1"]), err)
        state_seed.break_record("fleet", "K-1")
        code, out, err = self.status()
        self.assertEqual((code, [(r["key"], r["status"]) for r in json.loads(out)]), (0, [("K-1", "UNREADABLE")]), err)
        self.assertIn("K-1  UNREADABLE", err)

    def test_the_supervisor_survives_a_record_it_cannot_open(self):
        self.record("K-1")
        real, raised, ticked = tempo_fleet.load, [], []

        def load(key):
            if not raised:
                raised.append(1)
                raise tempo_fleet.tempo_os.Unreadable("cannot read K-1.json")
            return real(key)

        def tick(rec):
            ticked.append(1)

        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        with mock.patch.object(tempo_fleet, "load", load), mock.patch.object(tempo_fleet, "tick", tick):
            self.assertEqual(tempo_fleet.supervise("K-1"), 0)
        self.assertEqual((raised, ticked), ([1], [1]))
        self.assertIn("cannot read K-1.json", tempo_fleet.log_path("K-1").read_text())

    def test_a_ci_watch_is_not_left_running_when_the_record_cannot_be_read(self):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next",
                   "CI-WAIT: watch PR 7")
        ci = self.tmp / "ci.py"
        ci.write_text("import time\ntime.sleep(60)\n")
        rec = self.record(backend="headless", status="CI-WAIT", task="T-001", task_dir=str(d))
        real_load, real_popen, watches = tempo_fleet.load, subprocess.Popen, []

        def popen(cmd, *a, **k):
            proc = real_popen(cmd, *a, **k)
            if str(ci) in cmd:
                watches.append(proc)
                self.addCleanup(proc.wait)
                self.addCleanup(proc.kill)
            return proc
        reads = []

        def load(key):
            if watches:
                reads.append(1)
                if len(reads) > 2:  # update_if and its save read it first; then the watch loop
                    raise tempo_fleet.tempo_os.Unreadable("cannot read K-1.json")
            return real_load(key)
        with mock.patch.object(tempo_fleet, "CI_PY", ci), mock.patch.object(subprocess, "Popen", popen), \
                mock.patch.object(tempo_fleet, "load", load):
            with self.assertRaises(tempo_fleet.tempo_os.Unreadable):
                tempo_fleet.ci_step(rec, tempo_fleet.task_state(rec))
        self.assertEqual(len(watches), 1)
        self.assertIsNotNone(watches[0].poll(), "the CI watch still runs")

    def test_a_launch_keeps_the_terminal_when_the_record_cannot_be_read_after_the_start(self):
        rec = self.record("K-1", status="QUEUED")
        real_launch, real_read, started = tempo_fleet.Hc.launch, Path.read_text, []

        def launch(b, *a):
            got = real_launch(b, *a)
            started.append(1)
            return got

        def read_text(path, *a, **k):
            if started and path.name == "K-1.json":
                raise PermissionError(13, "Access is denied", str(path))
            return real_read(path, *a, **k)
        with mock.patch.object(tempo_fleet.Hc, "launch", launch), mock.patch.object(Path, "read_text", read_text):
            got = tempo_fleet.launch(rec)
        saved = tempo_fleet.load("K-1")
        self.assertEqual((saved["terminal"], saved["status"], len(saved["runs"])), (got["terminal"], "RUNNING", 1))
        self.assertGreater(saved["moves"], 1)  # QUEUED, STARTING, RUNNING

    def test_the_watcher_skips_a_poll_it_cannot_read(self):
        self.record("K-1", status="DONE", created=time.time() + 5)
        real, raised = tempo_fleet.records, []

        def records(unreadable=None):
            if not raised:
                raised.append(1)
                raise tempo_fleet.tempo_os.Unreadable("cannot read K-1.json")
            return real(unreadable)
        out = io.StringIO()
        with mock.patch.object(tempo_fleet, "records", records), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tempo_fleet.watch(once=True, max_s=30), 0)
        self.assertEqual(raised, [1])
        self.assertIn("K-1  DONE", out.getvalue())


class NotStarted(Base):
    """#253: a terminal at a shell prompt with no task and no turns never started claude."""

    def step(self, screen, turn=0, launched_ago=600):
        t0 = time.time() - launched_ago
        self.record(terminal="t1", created=t0, launched=t0,
                    runs=[{"start": t0, "backend": "hc", "terminal": "t1", "session_id": "sid", "turns": 0}])
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": turn, "screen": screen}}}))
        tempo_fleet.session_step(tempo_fleet.load("K-1"))
        return tempo_fleet.load("K-1")

    def test_a_null_turn_count_is_no_turns(self):
        rec = self.step("error\nPS C:\\repo> \n\n", turn=None)
        self.assertEqual(rec["status"], "STALLED")
        self.assertIn("claude did not start", rec["reason"])
        tempo_fleet.session_step(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STALLED")

    def test_a_prompt_behind_an_environment_name_is_a_shell_prompt(self):
        for prompt in ("(base) PS C:\\repo> ", "(.venv) PS C:\\repo> ", "(base) (.venv) PS C:\\repo> "):
            with self.subTest(prompt):
                self.assertEqual(self.step("error\n" + prompt)["status"], "STALLED")

    def resume(self, screen, turn=0):
        rec = self.step(screen, turn=turn)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.main(["resume", "K-1", "--", "fix it"])
        return rec, tempo_fleet.load("K-1")

    def test_resume_of_a_worker_that_never_started_opens_a_new_session(self):
        was, rec = self.resume("error\nPS C:\\repo> ")
        self.assertEqual((was["status"], rec["status"], self.hc()["sent"]), ("STALLED", "RELAUNCH", []))
        self.assertIn("add a thing", rec["pending"])
        self.assertIn("fix it", rec["pending"])
        tempo_fleet.tick(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual(len(rec["runs"]), 2)
        self.assertNotEqual(rec["terminal"], "t1")
        self.assertIn("fix it", rec["runs"][-1]["message"])

    def test_resume_types_into_a_session_that_holds_claude(self):
        for name, kw in (("has turns", {"screen": "PS C:\\repo> ", "turn": 2}), ("no prompt", {"screen": "> "})):
            with self.subTest(name):
                (self.fake / "hc.json").unlink(missing_ok=True)
                _, rec = self.resume(**kw)
                self.assertEqual((rec["status"], self.hc()["sent"]), ("STARTING", [["t1", "fix it"]]))

    def test_resume_types_nothing_into_a_screen_that_cannot_be_read(self):
        self.step("error\nPS C:\\repo> ")
        with mock.patch.object(tempo_fleet.Hc, "read", lambda *a, **k: ""), \
                contextlib.redirect_stdout(io.StringIO()), mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.main(["resume", "K-1", "--", "fix it"])
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], self.hc()["sent"]), ("RELAUNCH", []))
        tempo_fleet.tick(rec)
        self.assertEqual(len(tempo_fleet.load("K-1")["runs"]), 2)

    def test_a_claude_that_is_still_starting_stays_running(self):
        for name, kw in (("just launched", {"screen": "PS C:\\repo> ", "launched_ago": 20}),
                         ("no prompt", {"screen": "PS C:\\repo> claude\nloading"}),
                         ("has turns", {"screen": "PS C:\\repo> ", "turn": 2})):
            with self.subTest(name):
                self.assertEqual(self.step(**kw)["status"], "RUNNING")


class UnreadableAfterAnAction(Base):
    """A record that cannot be read once start, answer or resume has acted changes no exit code."""

    def run_main(self, *args, after):
        """Run main; every record read fails once `after` (a tempo_fleet function, or Class.method) has run."""
        *path, name = after.split(".")
        owner = tempo_fleet
        for part in path:
            owner = getattr(owner, part)
        real_after, real_load, acted = getattr(owner, name), tempo_fleet.load, []

        def act(*a, **k):
            got = real_after(*a, **k)
            acted.append(1)
            return got

        def load(key):
            if acted:
                raise tempo_fleet.tempo_os.Unreadable(f"cannot read {key}.json")
            return real_load(key)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(owner, name, act), mock.patch.object(tempo_fleet, "load", load), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = tempo_fleet.main([str(x) for x in args])
            except SystemExit as e:
                code = 1
                print(e.code, file=err)
        self.assertEqual(acted[:1], [1])
        return code, out.getvalue(), err.getvalue()

    def check(self, got, key="K-1"):
        code, out, err = got
        self.assertEqual(code, 0, out + err)
        self.assertIn(key, out)
        self.assertIn("NOTIFY:", out)
        self.assertIn(f"WARN: cannot read {key}.json", err)

    def test_the_notify_line_alone(self):
        self.record(started_by="")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tempo_fleet, "load", side_effect=tempo_fleet.tempo_os.Unreadable("cannot read K-1.json")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            tempo_fleet.print_notify("K-1")
        self.assertIn("NOTIFY:", out.getvalue())
        self.assertIn("--watch", out.getvalue())
        self.assertIn("WARN: cannot read K-1.json", err.getvalue())

    def test_resume(self):
        for after in ("wake", "ensure_supervisor"):
            with self.subTest(after):
                self.record(status="STALLED", backend="headless")
                with mock.patch.object(tempo_fleet, "spawn_supervisor"):
                    self.check(self.run_main("resume", "K-1", after=after))

    def test_answer(self):
        self.record(status="WAITING", backend="headless")
        with mock.patch.object(tempo_fleet, "spawn_supervisor"):
            self.check(self.run_main("answer", "K-1", "--", "yes", after="wake"))

    def test_start(self):
        with mock.patch.object(tempo_fleet, "resolve_config",
                               lambda repo: (dict(tempo_fleet.DEFAULTS), 3, [], 0)):
            self.check(self.run_main("start", "K-2", "--repo", self.repo, "--", "add a thing",
                                     after="spawn_supervisor"), "K-2")
            self.fleet("stop", "K-2")

    def live(self, **fields):
        """K-1 with a live hc session at claude's prompt."""
        self.record(terminal="t1", **fields)
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": "> "}}}))

    def unread(self):
        return mock.patch.object(tempo_fleet, "load",
                                 side_effect=tempo_fleet.tempo_os.Unreadable("cannot read K-1.json"))

    def start(self, after):
        with mock.patch.object(tempo_fleet, "resolve_config",
                               lambda repo: (dict(tempo_fleet.DEFAULTS), 3, [], 0)), \
                mock.patch.dict(os.environ, TEMPO_FLEET_HANDSHAKE="1"):
            return self.run_main("start", "K-2", "--repo", self.repo, "--", "add a thing", after=after)

    def test_start_spawns_when_reads_fail_from_the_save(self):
        self.check(self.start("tempo_state.new_record"), "K-2")
        deadline = time.time() + 30
        while time.time() < deadline and not tempo_fleet.load("K-2").get("terminal"):
            time.sleep(0.1)
        rec = tempo_fleet.load("K-2")
        self.fleet("stop", "K-2")
        self.assertTrue(rec["supervisor_pid"] and rec["terminal"], rec)

    def test_start_with_a_dead_supervisor_saves_failed(self):
        dead = mock.Mock(pid=99999)
        dead.poll.return_value = 0
        with mock.patch.object(tempo_fleet.tempo_os, "spawn", return_value=dead):
            code, out, err = self.start("tempo_state.new_record")
        self.assertEqual(code, 1, out + err)
        self.assertIn("the supervisor did not answer", err)
        self.assertEqual(tempo_fleet.load("K-2")["status"], "FAILED")
        with mock.patch.object(tempo_fleet, "spawn_supervisor"), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(tempo_fleet, "resolve_config",
                                  lambda repo: (dict(tempo_fleet.DEFAULTS), 3, [], 0)):
            self.assertEqual(tempo_fleet.main(["start", "K-2", "--repo", str(self.repo), "--", "again"]), 0)

    def sent_once(self, *args):
        with mock.patch.object(tempo_fleet, "spawn_supervisor") as spawn:
            got = self.run_main(*args, after="Hc.send")
        self.check(got)
        self.assertIn("SENT: K-1", got[1])
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STARTING")  # no task folder: not seen working yet (#281)
        self.assertEqual(self.hc()["sent"], [["t1", "yes"]])
        spawn.assert_called_once_with("K-1")

    def test_answer_after_the_send(self):
        self.live(status="WAITING")
        self.sent_once("answer", "K-1", "--", "yes")

    def test_resume_after_the_send(self):
        self.live(status="FAILED")
        self.sent_once("resume", "K-1", "--", "yes")

    def test_resume_after_a_relaunch_write(self):
        self.record(status="STALLED", backend="headless")
        with mock.patch.object(tempo_fleet, "spawn_supervisor") as spawn:
            self.check(self.run_main("resume", "K-1", after="wake"))
        spawn.assert_called_once_with("K-1")
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RELAUNCH")

    def test_wake_returns_the_saved_record_after_the_send(self):
        self.live(status="WAITING")
        rec, real, sent = tempo_fleet.load("K-1"), tempo_fleet.load, []
        send = tempo_fleet.Hc.send

        def sending(*a):
            send(*a)
            sent.append(1)

        def load(key):
            if sent:
                raise tempo_fleet.tempo_os.Unreadable(f"cannot read {key}.json")
            return real(key)
        with mock.patch.object(tempo_fleet.Hc, "send", sending), mock.patch.object(tempo_fleet, "load", load), \
                contextlib.redirect_stderr(io.StringIO()):
            got = tempo_fleet.wake(rec, "yes")
        self.assertEqual((got["status"], bool(got["sent_at"])), ("STARTING", True))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STARTING")

    def test_launch_saves_from_memory_once_the_old_session_ended(self):
        for name, fails in (("launches", False), ("launch fails", True)):
            with self.subTest(name):
                self.live(status="RELAUNCH")
                rec, real, ended = tempo_fleet.load("K-1"), tempo_fleet.load, []
                end = tempo_fleet.Hc.end

                def ending(*a):
                    end(*a)
                    ended.append(1)

                def load(key):
                    if ended:
                        raise tempo_fleet.tempo_os.Unreadable(f"cannot read {key}.json")
                    return real(key)
                patches = [mock.patch.object(tempo_fleet.Hc, "end", ending),
                           mock.patch.object(tempo_fleet, "load", load), contextlib.redirect_stderr(io.StringIO())]
                if fails:
                    patches.append(mock.patch.object(tempo_fleet.Hc, "launch", side_effect=tempo_fleet.NotStarted("no")))
                with contextlib.ExitStack() as stack:
                    for p in patches:
                        stack.enter_context(p)
                    got = tempo_fleet.launch(rec)
                saved = tempo_fleet.load("K-1")
                if fails:
                    self.assertEqual((saved["status"], saved["reason"]), ("STALLED", "launch failed: no"))
                else:
                    self.assertEqual((saved["status"], saved["terminal"]), ("RUNNING", got["terminal"]))
                    self.assertNotEqual(saved["terminal"], "t1")

    def test_spawn_supervisor_spawns_when_the_reset_cannot_read(self):
        self.record()
        alive = mock.Mock(pid=99999)
        alive.poll.return_value = None
        with self.unread(), mock.patch.object(tempo_fleet.tempo_os, "spawn", return_value=alive) as spawn, \
                mock.patch.dict(os.environ, TEMPO_FLEET_HANDSHAKE="0.2"), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(tempo_fleet.tempo_os.Unreadable):
                tempo_fleet.spawn_supervisor("K-1")
        spawn.assert_called_once()

    def test_stop_after_the_stop_flag(self):
        self.live()
        code, out, err = self.run_main("stop", "K-1", after="update")
        self.assertEqual(code, 0, out + err)
        self.assertIn("fleet record could not be read: check that its session ended", out)
        self.assertIn("WARN: cannot read K-1.json", err)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "ABORTED")
        self.assertNotEqual(self.hc()["terms"].get("t1", {}).get("state"), "live")

    def test_repair_goes_on_after_an_unconfirmed_spawn(self):
        for key in ("K-1", "K-2"):
            self.record(key, supervisor_pid=999999)
        out, err = io.StringIO(), io.StringIO()
        unread = tempo_fleet.tempo_os.Unreadable("cannot read K-1.json")
        with mock.patch.object(tempo_fleet, "spawn_supervisor", side_effect=[unread, 1]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(tempo_fleet.main(["repair"]), 0)
        self.assertIn("REPAIRED: K-1", out.getvalue())
        self.assertIn("REPAIRED: K-2", out.getvalue())
        self.assertIn("WARN: cannot read K-1.json", err.getvalue())

    def test_repair_takes_a_worker_with_no_supervisor_pid(self):
        self.record("K-1", status="QUEUED", created=time.time() - 120, updated=time.time() - 120)
        self.record("K-2", status="QUEUED", created=time.time(), updated=time.time())
        out = io.StringIO()
        with mock.patch.object(tempo_fleet, "spawn_supervisor") as spawn, contextlib.redirect_stdout(out):
            self.assertEqual(tempo_fleet.main(["repair"]), 0)
        spawn.assert_called_once_with("K-1")

    def test_task_dir_survives_an_unreadable_record(self):
        d = self.task("K-1")
        self.record()
        rec = tempo_fleet.load("K-1")
        with self.unread():
            self.assertEqual(tempo_fleet.task_dir(rec), d)
        self.assertEqual(rec["task"], d.name)


class UnreadableBeforeAnAction(Base):
    """A record that cannot be read before a command acts ends it with exit 1 and changes no worker."""

    live = UnreadableAfterAnAction.live

    def refused(self, *args, fails=lambda n, key: True, patches=(), sent=()):
        """Run main with `load` call number n of `key` failing when fails(n, key)."""
        real, calls = tempo_fleet.load, []

        def load(key):
            calls.append(key)
            if fails(len(calls), key):
                raise tempo_fleet.tempo_os.Unreadable(f"cannot read {key}.json")
            return real(key)
        err = io.StringIO()
        with mock.patch.object(tempo_fleet, "load", load), \
                mock.patch.object(tempo_fleet.tempo_os, "spawn") as spawn, \
                mock.patch.object(tempo_fleet.tempo_os, "kill") as kill, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err), \
                contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            code = tempo_fleet.main([str(x) for x in args])
        self.assertEqual(code, 1, err.getvalue())
        self.assertIn("K-1.json", err.getvalue())
        self.assertFalse(spawn.called or kill.called)
        self.assertEqual(json.loads((self.fake / "hc.json").read_text())["sent"], list(sent))

    def status(self, key="K-1"):
        return state_seed.read_record("fleet", key)["status"]

    def test_start(self):
        self.live(status="DONE")
        self.refused("start", "K-1", "--repo", self.repo, "--", "add a thing")
        self.assertEqual(self.status(), "DONE")

    def test_answer(self):
        self.live(status="WAITING")
        self.refused("answer", "K-1", "--", "yes")
        self.assertEqual(self.status(), "WAITING")

    def test_resume_when_the_read_in_wake_fails(self):
        self.live(status="FAILED")
        woken, wake = [], tempo_fleet.wake

        def waking(*a, **k):
            woken.append(1)
            return wake(*a, **k)
        self.refused("resume", "K-1", "--", "yes", fails=lambda n, key: bool(woken),
                     patches=[mock.patch.object(tempo_fleet, "wake", waking)])
        self.assertEqual(self.status(), "FAILED")

    def test_stop_when_the_stop_flag_cannot_be_written(self):
        self.live()
        self.refused("stop", "K-1", fails=lambda n, key: False, patches=[mock.patch.object(
            tempo_fleet, "_change", side_effect=tempo_fleet.tempo_os.Unreadable("cannot read K-1.json"))])
        self.assertEqual(self.status(), "RUNNING")

    def test_stop_all_goes_on_past_one_unreadable_worker(self):
        self.live()
        self.record("K-2")
        self.refused("stop", "--all", fails=lambda n, key: key == "K-1")
        self.assertEqual((self.status(), self.status("K-2")), ("RUNNING", "ABORTED"))

    def test_repair_when_the_listing_fails(self):
        self.live(supervisor_pid=999999)
        unread = tempo_fleet.tempo_os.Unreadable("cannot read K-1.json")
        self.refused("repair", fails=lambda n, key: False,
                     patches=[mock.patch.object(tempo_fleet, "records", side_effect=unread)])
        self.assertEqual(self.status(), "RUNNING")


class CannotBeRead(Base):
    """A worker whose task cannot be read is still looked at and stopped."""

    def worker(self, key="K-1", tid="T-001"):
        d = self.task(key, tid)
        self.record(key, backend="headless", task=tid, task_dir=str(d))
        return d

    def test_stop_records_the_stop_and_says_that_the_task_is_not_marked(self):
        state_seed.break_state(self.worker())
        out = self.fleet("stop", "K-1")
        self.assertIn("STOP: K-1 ABORTED; its task could not be read", out)
        self.assertNotIn("Traceback", out)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec.get("stop")), ("ABORTED", None))
        self.assertIn("its task could not be read", rec["reason"])
        self.assertIn("cannot be read", rec["reason"])
        self.assertIn("ABORTED", "\n".join(self.ledger_lines()))

    def test_stop_all_goes_on(self):
        state_seed.break_state(self.worker())
        self.worker("L-2", "T-002")
        self.fleet("stop", "--all")
        self.assertEqual([tempo_fleet.load(k)["status"] for k in ("K-1", "L-2")], ["ABORTED", "ABORTED"])

    def test_one_worker_is_shown_with_its_folder_and_log(self):
        d = self.worker()
        state_seed.break_state(d)
        for args, status in ((["K-1"], "RUNNING"), (["--wait", "K-1", "--max", "1"], "RUNNING")):
            with self.subTest(args):
                out = self.fleet("status", *args)
                self.assertNotIn("Traceback", out)
                self.assertTrue(out.startswith(f"K-1  {status}  "), out)
                self.assertIn(f"  task: {d}  UNREADABLE  ", out)
                self.assertIn("cannot be read", out)
                self.assertIn("attach: ", out)
                self.assertIn(f"  log: {tempo_fleet.log_path('K-1')}", out)
        self.assertIn("cannot be read", json.loads(self.fleet("status", "K-1", "--json"))["task_unreadable"])

    def test_a_child_in_the_archive_asks_nothing(self):
        child = self.repo / ".tempo" / "archive" / "T-002"
        state_seed.seed_task(child.parent, child.name, {"task": "T-002", "stage": "BUILD", "status": "WAITING-ON-JORGE",
                                                        "waiting": "esc-1.md", "children": {}})
        st = {"status": "RUNNING", "children": {"api": {"folder": str(child)}}}
        self.assertIsNone(tempo_fleet.asked(st))
        self.assertIsNone(tempo_fleet.waiting_line({"task_dir": str(self.repo)}, st))


class StateMachine(Base):
    """Status x command x backend edges of the worker state machine."""

    def term(self, status="idle", screen="", state="live", key="K-1"):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": key, "tempo-fleet-run": "run1"}, "state": state,
            "status": status, "turn": 4, "screen": screen}}}))

    def workspace(self, child_next="CI-WAIT: watch PR 5", parent_next="CI-WAIT: children watch their PRs (6.8.1)"):
        """A workspace parent at 6.8.1 with one child in another repo at its watch."""
        ws = self.tmp / "ws"
        lib = self.tmp / "lib"
        subprocess.run(["git", "init", "-q", str(lib)], check=True)
        p = ws / ".tempo" / "W-1"
        c = lib / ".tempo" / "W-1"
        for d, flow, parent in ((p, "WORKSPACE", None), (c, "FEATURE", str(p))):
            self.state("init", d, "--task", "W-1", "--flow", flow, "--title", "t", "--base-branch", "main",
                       "--base-commit", "abc", *(["--parent", parent] if parent else []), fleet="WS" if not parent else None)
        self.state("child", p, "lib", "--folder", c)
        self.state("set", c, "--stage", "CI-WAIT", "--pr", "https://github.com/o/lib/pull/5", "--next", child_next)
        self.state("set", p, "--stage", "CI-WAIT", "--next", parent_next)
        return ws, p, c

    def resumed_on(self, old, **fields):
        """A task that ended `old` 120 s ago, resumed 60 s ago: the new session has not written its state yet."""
        d = self.task("K-1")
        self.write_status(d, old)
        state_seed.set_written(d, time.time() - 120)
        self.record(task="T-001", task_dir=str(d), resumed_from=old, resumed_at=time.time() - 60, **fields)
        return d

    def write_status(self, d, status):
        state_seed.set_status(d, status)

    @contextlib.contextmanager
    def written_during_the_look(self, d, status):
        """state.json is written between a look's read of it and its check of whether the status is the old one."""
        real = tempo_fleet.resumed_unseen

        def write_first(*args):
            self.write_status(d, status)
            return real(*args)

        with mock.patch.object(tempo_fleet, "resumed_unseen", write_first):
            yield

    def look(self):
        return tempo_fleet.tick(tempo_fleet.load("K-1"))

    def status_now(self):
        return tempo_fleet.load("K-1")["status"]

    def test_a_resume_written_during_a_look_does_not_end_its_session(self):
        self.term(status="working")
        d = self.resumed_on("ABORTED", terminal="t1", runs=[{"start": time.time() - 60}])
        with self.written_during_the_look(d, "RUNNING"):
            self.assertIsNotNone(self.look())
        self.assertEqual(self.status_now(), "RUNNING")
        self.assertIsNotNone(self.look())
        self.assertEqual(self.status_now(), "RUNNING")
        self.write_status(d, "ABORTED")
        self.assertIsNone(self.look())
        self.assertEqual(self.status_now(), "ABORTED")

    def test_a_new_end_written_during_a_look_ends_the_session_at_the_next_look(self):
        self.term(status="working")
        d = self.resumed_on("ABORTED", terminal="t1", runs=[{"start": time.time() - 60}])
        with self.written_during_the_look(d, "ABORTED"):
            self.assertIsNotNone(self.look())
        self.assertEqual(self.status_now(), "RUNNING")
        self.assertIsNone(self.look())
        self.assertEqual(self.status_now(), "ABORTED")

    def test_a_resume_written_during_a_look_does_not_end_a_paused_worker(self):
        d = self.resumed_on("ABORTED", status="PAUSED", pause={"at": 1.0, "by": "you"})
        with self.written_during_the_look(d, "RUNNING"):
            self.assertIsNotNone(self.look())
        self.assertEqual(self.status_now(), "PAUSED")

    def test_a_resume_written_during_a_look_does_not_end_a_headless_task(self):
        d = self.resumed_on("ABORTED", backend="headless", pid=None, log_offset=0, runs=[{"start": time.time() - 60}])
        with self.written_during_the_look(d, "RUNNING"):
            self.look()
        self.assertEqual(self.status_now(), "STALLED")  # its run ended, its task did not

    def test_a_resume_written_during_a_look_is_not_settled_as_dropped(self):
        d = self.resumed_on("DROPPED", backend="headless", status="WAITING", supervisor_pid=None,
                            runs=[{"start": time.time() - 9, "end": time.time() - 5}])
        with self.written_during_the_look(d, "RUNNING"):
            tempo_fleet.settle_dropped(tempo_fleet.load("K-1"))
        self.assertEqual(self.status_now(), "WAITING")

    def test_a_headless_workspace_parent_at_ci_wait_watches_its_childrens_prs(self):
        ws, p, c = self.workspace()
        st = tempo_state.read(p)
        self.assertEqual(st["prs"], [])  # the parent has no PR of its own (orchestrator 6.8.1)
        fake_ci = self.tmp / "fake_ci.py"
        fake_ci.write_text("import json, os, sys\nopen(os.path.join(os.environ['FAKE'], 'ci-calls.jsonl'), 'a')"
                           ".write(json.dumps(sys.argv[1:]) + '\\n')\nprint('RED: lint failed')\n")
        rec = self.record(key="WS", backend="headless", status="CI-WAIT", repo=str(ws), cwd=str(ws), task="W-1",
                          task_dir=str(p), runs=[{"start": 1, "end": 2}])
        with mock.patch.object(tempo_fleet, "CI_PY", fake_ci):
            self.assertEqual(tempo_fleet.tick(rec), 0)
        (call,) = [json.loads(x) for x in (self.fake / "ci-calls.jsonl").read_text().splitlines()]
        flag = lambda f: call[call.index(f) + 1]
        self.assertEqual((flag("--pr"), flag("--repo"), flag("--ack")),
                         ("5", str(self.tmp / "lib"), str(c / "ci" / "reviews-read.txt")))
        rec = tempo_fleet.load("WS")
        self.assertEqual(rec["status"], "RELAUNCH")  # the verdict names the child's PR for resume 4.2.1
        self.assertEqual(rec["pending"], "/tempo:resume W-1 ci-verdict: PR https://github.com/o/lib/pull/5: RED: lint failed")
        self.assertEqual(tempo_fleet.pr_of(st), "https://github.com/o/lib/pull/5")

    def test_a_workspace_dependency_is_ready_with_its_childrens_prs_and_when_done(self):
        ws, p, c = self.workspace()
        self.record(key="WS", status="CI-WAIT", repo=str(ws), cwd=str(ws), task="W-1", task_dir=str(p))
        self.assertEqual(tempo_fleet.dep_state("WS")[:2], (True, False))
        self.state("set", c, "--stage", "DONE")
        self.state("set", p, "--stage", "DONE")
        st = tempo_state.read(p)
        st["children"] = {}  # even with no child PR on record, a DONE workspace shipped
        state_seed.seed_task(p.parent, p.name, st)
        self.record(key="WS", status="DONE", repo=str(ws), cwd=str(ws), task="W-1", task_dir=str(p))
        self.assertEqual(tempo_fleet.dep_state("WS")[:2], (True, False))

    def test_a_headless_workspace_parent_watches_with_green_max_from_the_config(self):
        ws, p, c = self.workspace()
        fake_ci = self.tmp / "fake_ci.py"
        fake_ci.write_text("import json, os, sys\nopen(os.path.join(os.environ['FAKE'], 'ci-calls.jsonl'), 'a')"
                           ".write(json.dumps(sys.argv[1:]) + '\\n')\nprint('RED: lint failed')\n")
        for minutes, want in ((10, ["--green-max", "600"]), (0, None), (None, None)):
            (self.fake / "ci-calls.jsonl").unlink(missing_ok=True)
            fields = {} if minutes is None else {"merge_wait_minutes": minutes}  # a record from before the key: off
            rec = self.record(key="WS", backend="headless", status="CI-WAIT", repo=str(ws), cwd=str(ws), task="W-1",
                              task_dir=str(p), runs=[{"start": 1, "end": 2}], **fields)
            st = tempo_state.read(p)
            with mock.patch.object(tempo_fleet, "CI_PY", fake_ci), mock.patch.object(tempo_fleet, "wake", lambda *a, **k: None):
                tempo_fleet.ci_step(rec, st)
            (call,) = [json.loads(x) for x in (self.fake / "ci-calls.jsonl").read_text().splitlines()]
            if want:
                self.assertEqual(call[call.index("--green-max"):call.index("--green-max") + 2], want)
            else:
                self.assertNotIn("--green-max", call)

    def test_a_parked_workspace_parent_names_the_child_pr_that_waits_on_the_merge(self):
        r1, r2 = self.tmp / "r1", self.tmp / "r2"
        for d, state in ((r1, {"status": "DONE", "stage": "DONE",
                               "prs": [{"url": "https://github.com/o/r1/pull/5", "state": "MERGED", "main": True}]}),
                         (r2, {"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": str(r2 / "pr.md"),
                               "prs": [{"url": "https://github.com/o/r2/pull/8", "state": "OPEN", "main": True}]})):
            d.mkdir()
            state_seed.seed_task(d.parent, d.name, state)
        nxt = "CI-WAIT 6.8.1: o/r2#8 green and approved, waiting on merge; o/r1#5 merged"
        st = {"flow": "WORKSPACE", "status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md", "prs": [],
              "next": nxt, "children": {"r1": {"folder": str(r1)}, "r2": {"folder": str(r2)}}}
        self.assertEqual(tempo_fleet.pr_of(st), "https://github.com/o/r1/pull/5")  # pr_of is the first child's, as before
        rec = self.record(key="WS", backend="headless", status="CI-WAIT", task="W-1")
        text = tempo_fleet.wait_text(rec, st)
        self.assertTrue(text.startswith("PR https://github.com/o/r2/pull/8 waits on you (a merge or an approval)"), text)
        self.assertNotIn("r1/pull/5", text)

    def test_a_workspace_parent_whose_child_is_inside_a_round_is_not_parked(self):
        ws, p, c = self.workspace(child_next="CI round 1: fix F-1 in WO-01")
        self.assertFalse(tempo_fleet.ci_parked(tempo_state.read(p)))
        self.state("set", c, "--next", "CI-WAIT: watch PR 5")
        self.assertTrue(tempo_fleet.ci_parked(tempo_state.read(p)))

    def test_a_headless_run_that_ends_inside_a_ci_round_stalls(self):
        p = tempo_fleet.log_path("K-1", "jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"type": "result", "is_error": True, "subtype": "error_during_execution"}) + "\n")
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7",
                   "--next", "CI round 2: rebuild WO-01 after the integrate FAIL")
        rec = self.record(backend="headless", status="RUNNING", runs=[{"start": time.time() - 60}], log_offset=0, pid=None)
        self.assertIsNone(tempo_fleet.tick(rec))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "STALLED")
        self.assertIn("CI round 2", rec["reason"])
        # a record left at CI-WAIT (an older fleet) whose task is inside a round is not watched either
        rec = self.record(backend="headless", status="CI-WAIT", task_dir=str(d), runs=[{"start": 1, "end": 2}])
        with mock.patch.object(tempo_fleet, "ci_step", side_effect=AssertionError("watched a round")):
            tempo_fleet.tick(rec)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STALLED")

    def test_an_idle_session_inside_a_ci_round_is_checked_for_limits_and_stalls(self):
        self.term(screen="You've hit your limit · resets 3pm (UTC)\n")
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7",
                   "--next", "CI round 1: fix F-1 in WO-01")
        fleet = {**tempo_fleet.DEFAULTS, "stall_minutes": 1, "limit_max_hours": 48}
        tempo_fleet.tick(self.record(terminal="t1", launched=time.time() - 7200, fleet=fleet))
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["limits_hit"]), ("LIMIT", 1))
        self.term(screen="")
        state_seed.set_written(d, time.time() - 7200, events=True)
        tempo_fleet.tick(self.record(terminal="t1", launched=time.time() - 7200, fleet=fleet, task="T-001",
                                     task_dir=str(d)))  # as the first look cached it: the worker has a task folder
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STALLED")

    def test_words_for_a_starting_worker_are_refused_and_an_answer_during_the_launch_is_kept(self):
        self.record(status="STARTING", task="T-001")
        self.assertIn("is starting a new run", self.fleet("resume", "K-1", "--", "use the v2 API", code=1))
        rec = self.record(status="STARTING", terminal=None)

        def slow_launch(b, r, argv, env):  # an answer is recorded while `hc run` starts the session
            tempo_fleet.update("K-1", status="RELAUNCH", pending="/tempo:feature --auto add a thing use v2", by_you=True)
            return {"terminal": "t9", "name": "n"}
        with mock.patch.object(tempo_fleet.Hc, "launch", slow_launch):
            tempo_fleet.launch(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["pending"]), ("RELAUNCH", "/tempo:feature --auto add a thing use v2"))

    def test_an_answer_that_lands_during_a_supervisor_step_is_not_reported_over(self):
        self.term()
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        stale = self.record(terminal="t1", status="WAITING", task="T-001", task_dir=str(d), runs=[{"start": 1}])
        real, once = tempo_fleet.Hc.probe, []

        def probe(b, r):
            if not once:  # the supervisor's probe: Jorge's answer lands meanwhile
                once.append(1)
                tempo_fleet.cmd_answer(mock.Mock(key="K-1", text=["option", "a"]))
            return {**real(b, r), "status": "idle", "turn": None}  # tmux gives no turn: nothing reloads the record
        with mock.patch.object(tempo_fleet.Hc, "probe", probe), mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.session_step(stale)
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "RUNNING")
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 option a"]])

    def test_a_limit_reset_behind_a_dialog_is_blocked_and_resumes_once_it_is_gone(self):
        self.term(status="blocked")
        d = self.task("K-1")
        rec = self.record(terminal="t1", status="LIMIT", limit_until=time.time() - 1, task="T-001", task_dir=str(d))
        tempo_fleet.tick(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "BLOCKED")
        self.assertIn(rec["status"], tempo_fleet.NEEDS_YOU)  # status --wait tells you
        self.assertIn("shows a dialog", rec["reason"])
        tempo_fleet.tick(rec)  # still blocked: nothing typed, the reason stays
        self.assertEqual((tempo_fleet.load("K-1")["reason"], self.hc()["sent"]), (rec["reason"], []))
        self.set_hc("t1", status="idle")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001"]])
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RUNNING")

    def busy(self, n):
        """n workers that hold a slot (the test patches sup_alive: each counts as supervised)."""
        for i in range(n):
            self.record(key=f"B-{i}", status="RUNNING")

    def test_a_relaunch_that_comes_on_its_own_waits_for_a_slot_and_yours_does_not(self):
        self.busy(3)
        with mock.patch.object(tempo_fleet, "sup_alive", lambda r: True), \
                mock.patch.object(tempo_fleet, "launch") as launched:
            rec = self.record(backend="headless", status="RELAUNCH", pending="/tempo:resume T-001 ci-verdict: RED")
            tempo_fleet.tick(rec)
            rec = tempo_fleet.load("K-1")
            self.assertEqual((rec["status"], rec["pending"]), ("QUEUED", "/tempo:resume T-001 ci-verdict: RED"))
            self.assertIn("slot: 3 of 3", rec["reason"])
            launched.assert_not_called()
            limit = self.record(key="L-1", status="LIMIT", limit_until=time.time() - 1)
            tempo_fleet.tick(limit)
            self.assertEqual(tempo_fleet.load("L-1")["status"], "LIMIT")  # the reset waits for a slot too
            self.assertIn("usage limit reset; waits: slot", tempo_fleet.load("L-1")["reason"])
            tempo_fleet.tick(self.record(backend="headless", status="RELAUNCH", pending="/tempo:resume T-001 go",
                                         by_you=True))
            launched.assert_called_once()  # yours runs at once, over the cap
            tempo_fleet.update("B-0", status="DONE")
            tempo_fleet.queue_step(self.record(backend="headless", status="QUEUED", runs=[{"start": 1, "end": 2}],
                                               after=["GONE"], pending="/tempo:resume T-001 ci-verdict: RED"))
            self.assertEqual(launched.call_args[0][1], "/tempo:resume T-001 ci-verdict: RED")

    def test_a_pr_that_waits_on_your_merge_is_no_question(self):
        self.term()
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7",
                   "--next", "CI-WAIT: green, waiting on merge")
        (d / "pr.md").write_text("# PR\n")
        self.state("wait", d, "pr.md")
        tempo_fleet.tick(self.record(terminal="t1", task="T-001", task_dir=str(d)))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIn("PR https://github.com/o/r/pull/7 waits on you", rec["reason"])
        self.fleet("resume", "K-1")  # bare: the orchestrator says /tempo:resume picks it up
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001"]])
        self.set_hc("t1", status="idle")  # before the resume clears the wait, it is not reported again
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RUNNING")

    def parked_on_merge(self, next_="CI-WAIT: green, waiting on merge", **fields):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", next_)
        (d / "pr.md").write_text("# PR\n")
        self.state("wait", d, "pr.md")
        return d, self.record(terminal="t1", task="T-001", task_dir=str(d),
                              runs=[{"start": 1, "session_id": "sid"}], **fields)

    def step(self, idle=True):
        """One supervisor step; idle: the grace a parked session gets is over."""
        with mock.patch.object(tempo_fleet, "PARK_GRACE", 0 if idle else 1000):
            return tempo_fleet.tick(tempo_fleet.load("K-1"))

    def open_terms(self):
        return "t1" in self.hc()["terms"]

    def park_in_space(self, next_="CI-WAIT: green, waiting on merge"):
        self.herdr_up(spaces={"sp1": {"name": "tempo: K-1", "terminal": "t1"}})
        self.term()
        return self.parked_on_merge(next_, space="sp1")[0]

    def test_a_worker_parked_on_its_merge_closes_its_session_and_space_and_resumes_in_a_new_one(self):
        for next_ in ("CI-WAIT: green, waiting on merge", "CI-WAIT: changes requested by bo, waiting on their re-review"):
            with self.subTest(next_):
                shutil.rmtree(self.repo / ".tempo", True)
                self.park_in_space(next_)
                self.step(idle=False)
                self.assertTrue(self.open_terms())  # just parked, or in use a moment ago
                before = tempo_fleet.load("K-1")
                self.step()
                self.assertFalse(self.open_terms())
                self.assertEqual(self.herdr()["closed"], ["sp1"])
                self.assertGreater(self.step(), 0)  # still supervised
                rec = tempo_fleet.load("K-1")
                self.assertEqual((rec["status"], rec["reason"], rec["moves"]), ("WAITING", before["reason"], before["moves"]))
                self.assertTrue(rec["runs"][-1]["end"])
                self.assertIn("claude --resume sid", self.fleet("status", "K-1"))
        with mock.patch.object(tempo_fleet, "ensure_supervisor"), mock.patch("builtins.print"):
            tempo_fleet.main(["resume", "K-1"])
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["pending"]), ("RELAUNCH", "/tempo:resume T-001"))
        self.step()
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec.get("session_closed")), ("RUNNING", None))
        self.assertEqual(self.hc()["terms"][rec["terminal"]]["state"], "live")

    def test_a_closed_worker_whose_task_goes_on_or_ends_by_hand_is_followed(self):
        d = self.park_in_space()
        self.step()
        self.state("wait", d, "--clear")  # `/tempo:resume` in a session of yours
        self.assertGreater(self.step(), 0)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")  # no stall
        self.state("set", d, "--stage", "DONE")
        self.assertIsNone(self.step())
        self.assertEqual(tempo_fleet.load("K-1")["status"], "DONE")

    def test_a_close_that_fails_is_tried_again_at_the_next_poll(self):
        self.park_in_space()
        with mock.patch.object(tempo_fleet.Hc, "end"):
            for _ in range(2):
                self.assertGreater(self.step(), 0)  # never 0: that would spin
        self.assertIsNone(tempo_fleet.load("K-1").get("session_closed"))
        self.assertNotIn("closed the session", tempo_fleet.log_path("K-1").read_text())
        self.set_herdr(ls_down=True)  # the space could not be closed with it
        self.step()
        self.assertTrue(self.open_terms())
        self.set_herdr(ls_down=False)
        self.step()
        self.assertFalse(self.open_terms())
        self.assertEqual(self.herdr()["closed"], ["sp1"])

    def test_a_close_whose_check_gets_no_answer_still_counts_as_the_fleets(self):
        d = self.park_in_space()
        probe, n = tempo_fleet.Hc.probe, []

        def third_fails(b, rec):  # the step's look, the one before the close, the one after it
            n.append(1)
            if len(n) == 3:
                raise tempo_fleet.Unreachable("server busy")
            return probe(b, rec)
        with mock.patch.object(tempo_fleet.Hc, "probe", third_fails):
            self.step()
        self.assertFalse(self.open_terms())
        self.assertGreater(self.step(), 0)  # still supervised
        self.assertTrue(tempo_fleet.load("K-1")["runs"][-1]["end"])
        self.state("wait", d, "--clear")
        self.state("set", d, "--stage", "DONE")
        self.assertIsNone(self.step())
        self.assertEqual(tempo_fleet.load("K-1")["status"], "DONE")
        self.assertIn("claude --resume sid", self.fleet("status", "K-1"))

    def test_a_closed_worker_that_parked_for_a_pause_by_hand_is_paused_and_resumed(self):
        d = self.park_in_space()
        self.step()
        with mock.patch.object(tempo_fleet, "ensure_supervisor"), mock.patch("builtins.print"):
            tempo_fleet.main(["pause", "K-1"])
        self.state("wait", d, "--clear")
        st = tempo_state.read(d)
        st["paused"] = {"pause": tempo_fleet.load("K-1")["pause"]["at"]}  # what `tempo_state.py pause` leaves
        state_seed.seed_task(d.parent, d.name, st)
        self.step()
        paused = tempo_fleet.load("K-1")
        self.assertEqual(paused["status"], "PAUSED")
        with mock.patch.object(tempo_fleet, "ensure_supervisor"), mock.patch("builtins.print"):
            tempo_fleet.main(["resume", "K-1"])
        self.assertEqual(tempo_fleet.load("K-1")["status"], "RELAUNCH")
        # or resumed by hand once more: followed to its end, never a stall
        tempo_fleet._save({**paused, "pause": None})
        st.pop("paused")
        state_seed.seed_task(d.parent, d.name, st)
        self.assertGreater(self.step(), 0)
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        self.state("set", d, "--stage", "DONE")
        self.assertIsNone(self.step())
        self.assertEqual(tempo_fleet.load("K-1")["status"], "DONE")

    def test_a_parked_session_that_ends_by_itself_is_still_followed(self):
        self.park_in_space()
        self.step(idle=False)
        self.set_hc("t1", state="finished")  # you closed it, or the fleet's kill landed late
        self.assertGreater(self.step(), 0)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["session_closed"]), ("WAITING", True))

    def test_a_step_never_takes_back_the_time_an_answer_wrote(self):
        self.term()
        self.record(terminal="t1", last_working=1, runs=[{"start": 1, "turns": 4}])
        probe = tempo_fleet.Hc.probe

        def answered_meanwhile(b, rec):
            out = probe(b, rec)
            tempo_fleet.update("K-1", last_working=12345.0)
            return out
        with mock.patch.object(tempo_fleet.Hc, "probe", answered_meanwhile), \
                mock.patch.object(tempo_fleet, "task_state", return_value=None):
            self.step()
        self.assertEqual(tempo_fleet.load("K-1")["last_working"], 12345.0)

    def test_words_on_their_way_into_a_parked_session_are_never_lost_to_its_close(self):
        self.park_in_space()
        self.step(idle=False)
        rec = tempo_fleet.load("K-1")
        q = tempo_fleet.asked(tempo_fleet.task_state(rec))
        send, tried = tempo_fleet.Hc.send, []

        def racing(b, r, text):
            tried.append(tempo_fleet.close_parked(rec, q))
            send(b, r, text)
            tried.append(tempo_fleet.close_parked(rec, q))
        with mock.patch.object(tempo_fleet.Hc, "send", racing):
            tempo_fleet.wake(rec, "merge is held, wait")
        self.assertEqual(tried, [False, False])
        self.assertTrue(self.open_terms())
        self.assertIsNone(tempo_fleet.load("K-1").get("sending"))
        with mock.patch.object(tempo_fleet.Hc, "send", side_effect=RuntimeError("no")), self.assertRaises(RuntimeError):
            tempo_fleet.wake(rec, "again")
        self.assertIsNone(tempo_fleet.load("K-1").get("sending"))

    def test_a_task_with_a_second_open_pr_keeps_its_session(self):
        self.term()
        d, _ = self.parked_on_merge()
        self.state("pr", d, "add", "https://github.com/o/r2/pull/8", "--base", "main", "--checkout", self.repo)
        self.step()
        self.step()
        self.assertTrue(self.open_terms())  # it may still watch that PR
        self.state("pr", d, "merged", "https://github.com/o/r2/pull/8")
        self.step()
        self.assertFalse(self.open_terms())

    def test_a_tmux_worker_parked_on_its_merge_closes_its_session_but_not_over_a_dialog(self):
        live = {"alive": True, "status": "idle", "turn": None}
        screens = ["Do you want to proceed?\n\u276f 1. Yes\n  2. No\n", "PR 7 is green and waits on a merge.\n> "]
        self.parked_on_merge(backend="tmux")
        for screen, ended in zip(screens, (0, 1)):
            with mock.patch.object(tempo_fleet.Tmux, "read", return_value=screen), \
                    mock.patch.object(tempo_fleet.Tmux, "probe", side_effect=[live, live, {"alive": False}]), \
                    mock.patch.object(tempo_fleet.Tmux, "end") as end:
                self.step()
                self.assertEqual(end.call_count, ended, screen)

    def test_a_parked_session_that_works_shows_a_dialog_or_was_resumed_stays_open(self):
        self.parked_on_merge(status="WAITING")
        for status in ("working", "blocked"):
            self.term(status=status)
            self.step()
            self.assertTrue(self.open_terms(), status)
        self.term()
        rec = tempo_fleet.load("K-1")
        q = tempo_fleet.asked(tempo_fleet.task_state(rec))
        for fields in ({"answered": q}, {"status": "RUNNING"}, {"stop": True}, {"run_id": "run2"}):
            tempo_fleet._save({**rec, **fields})
            self.assertFalse(tempo_fleet.close_parked(rec, q), fields)
            self.assertTrue(self.open_terms(), fields)

    def test_a_turn_in_a_parked_session_starts_its_grace_again(self):
        self.term()
        self.parked_on_merge()
        self.step(idle=False)
        tempo_fleet.update("K-1", last_working=1)
        self.set_hc("t1", turn=9)  # you asked it something, and it replied between two looks
        self.step(idle=False)
        self.assertGreater(tempo_fleet.load("K-1")["last_working"], time.time() - 60)

    def test_status_of_an_ended_worker_whose_session_is_open_says_how_to_attach(self):
        self.term()
        self.record(status="ABORTED", terminal="t1", runs=[{"start": 1, "end": 2, "session_id": "sid"}])
        self.assertIn("hc attach t1", self.fleet("status", "K-1"))

    def test_a_worker_with_a_question_or_at_its_ci_watch_keeps_its_session(self):
        self.term()
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        self.record(terminal="t1", task="T-001", task_dir=str(d))
        for _ in range(3):
            self.step()
        self.assertEqual(tempo_fleet.load("K-1")["status"], "CI-WAIT")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        for _ in range(3):
            self.step()
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        self.assertTrue(self.open_terms())

    def test_a_headless_green_pr_waiting_on_its_merge_is_watched_until_it_merges(self):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7",
                   "--next", "CI-WAIT: green, waiting on merge")
        (d / "pr.md").write_text("# PR\n")
        self.state("wait", d, "pr.md")
        rec = self.record(backend="headless", status="RUNNING", task="T-001", task_dir=str(d),
                          runs=[{"start": 1, "end": 2}], pid=None)
        self.assertEqual(tempo_fleet.tick(rec), 0)
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "CI-WAIT")
        self.assertIn("waits on you", rec["reason"])
        flip = self.tmp / "flip"
        fake_ci = self.tmp / "fake_ci.py"
        fake_ci.write_text(f"import os\nif os.path.exists({str(flip)!r}):\n    print('MERGED: https://github.com/o/r/pull/7')\n"
                           f"else:\n    open({str(flip)!r}, 'w').close(); print('TIMEOUT: green')\n")
        with mock.patch.object(tempo_fleet, "CI_PY", fake_ci):
            self.assertEqual(tempo_fleet.tick(rec), 0)  # still green: no news, watch again
            self.assertEqual(tempo_fleet.load("K-1")["status"], "CI-WAIT")
            self.assertEqual(tempo_fleet.tick(tempo_fleet.load("K-1")), 0)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec["pending"]),
                         ("RELAUNCH", "/tempo:resume T-001 ci-verdict: MERGED: https://github.com/o/r/pull/7"))

    def test_a_draft_gate_pr_is_a_question_only_your_words_answer(self):
        """A --draft (or HIGH-risk) GATE-PR waits on pr.md outside CI-WAIT. Resume step 5 shows it again on a bare
        resume, so the fleet asks for words, and the gate shown again after them is reported again."""
        self.term()
        d = self.repo / ".tempo" / "T-001"
        self.state("init", d, "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", "--draft", "--autopilot", fleet="K-1")
        self.state("set", d, "--stage", "SHIP", "--pr", "https://github.com/o/r/pull/7", "--next", "GATE-PR")
        (d / "pr.md").write_text("# PR\n")
        self.state("wait", d, "pr.md")
        tempo_fleet.tick(self.record(terminal="t1", task="T-001", task_dir=str(d)))
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIn("GATE-PR", rec["reason"])
        self.assertIn("answer K-1 <words>", rec["reason"])
        out = self.fleet("resume", "K-1", code=1)
        self.assertIn("waits on you", out)
        self.assertEqual(self.hc()["sent"], [])
        self.fleet("answer", "K-1", "--", "it is ready, watch it")
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 it is ready, watch it"]])
        self.state("wait", d, "--clear")  # resume step 5: other words show the gate again, as a new wait
        self.state("wait", d, "pr.md")
        self.set_hc("t1", status="idle")
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")

    def child_waits_setup(self, child_stage="BUILD"):
        ws, p, c = self.workspace()
        self.state("set", p, "--stage", "BUILD", "--next", "6.6.8: children build")
        self.state("set", c, "--stage", child_stage, "--next", "x")
        (c / "esc-1.md").write_text("# Escalation: COSTLY\n")
        self.state("wait", c, "esc-1.md")
        return ws, p, c

    def test_a_workspace_child_that_stops_for_you_is_reported_and_never_resumed_bare(self):
        ws, p, c = self.child_waits_setup()
        rec = self.record(key="WS", backend="headless", status="RUNNING", repo=str(ws), cwd=str(ws), task="W-1",
                          task_dir=str(p), runs=[{"start": time.time() - 5}], pid=None)
        self.assertIsNone(tempo_fleet.tick(rec))
        rec = tempo_fleet.load("WS")
        self.assertEqual(rec["status"], "WAITING")
        self.assertIn(f"TEMPO WAITING: W-1 BUILD {(c / 'esc-1.md').as_posix()}", rec["reason"])
        os.chdir(ws)  # the control words reach the workers of the folder they run from (#269)
        out = self.fleet("resume", "WS", code=1)
        self.assertIn("esc-1.md", out)
        self.assertEqual(tempo_fleet.load("WS")["status"], "WAITING")
        with mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.cmd_answer(mock.Mock(key="WS", text=["take", "b"]))
        rec = tempo_fleet.load("WS")
        self.assertEqual((rec["status"], rec["pending"]), ("RELAUNCH", "/tempo:resume W-1 take b"))
        # an hc worker sees it the same way, and a child's CI-STUCK keeps its parent from parking at the watch
        self.state("wait", c, "--clear")
        self.state("set", c, "--stage", "CI-WAIT", "--pr", "https://github.com/o/lib/pull/5", "--next", "CI-WAIT: watch PR 5")
        self.state("set", p, "--stage", "CI-WAIT", "--next", "CI-WAIT: children watch their PRs (6.8.1)")
        self.assertTrue(tempo_fleet.ci_parked(tempo_state.read(p)))
        (c / "esc-2.md").write_text("# Escalation: CI-STUCK\n")
        self.state("wait", c, "esc-2.md")
        self.assertFalse(tempo_fleet.ci_parked(tempo_state.read(p)))
        self.term(key="WS")
        tempo_fleet.tick(self.record(key="WS", terminal="t1", repo=str(ws), cwd=str(ws), task="W-1",
                                     task_dir=str(p), status="CI-WAIT", run_id="run1"))
        self.assertEqual(tempo_fleet.load("WS")["status"], "WAITING")

    def test_a_slice_that_stops_for_you_is_never_resumed_bare(self):
        self.term()
        parent = self.task("K-1")
        self.state("set", parent, "--stage", "SLICES", "--next", "Slices S-1 to S-3")
        piece = self.repo / ".tempo" / "T-001-s1"
        self.state("init", piece, "--task", "T-001-s1", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", "--parent", parent)
        self.state("child", parent, "S-1", "--folder", piece)
        (piece / "esc-3.md").write_text("# Escalation: REVIEW-LIMIT\n")
        self.state("wait", piece, "esc-3.md")
        tempo_fleet.tick(self.record(terminal="t1", task="T-001", task_dir=str(parent)))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        out = self.fleet("resume", "K-1", code=1)
        self.assertIn("waits on you", out)
        self.assertIn("esc-3.md", out)
        self.assertEqual((self.hc()["sent"], tempo_fleet.load("K-1")["status"]), ([], "WAITING"))

    def test_a_waiting_slice_of_a_split_workspace_child_is_the_workers_wait(self):
        ws, lib = self.tmp / "ws", self.tmp / "lib"
        subprocess.run(["git", "init", "-q", str(lib)], check=True)
        p, c, piece = ws / ".tempo" / "W-1", lib / ".tempo" / "W-1", lib / ".tempo" / "W-1-s1"
        for d, tid, flow, parent in ((p, "W-1", "WORKSPACE", None), (c, "W-1", "FEATURE", p), (piece, "W-1-s1", "FEATURE", c)):
            self.state("init", d, "--task", tid, "--flow", flow, "--title", "t", "--base-branch", "main",
                       "--base-commit", "abc", *(["--parent", parent] if parent else []), fleet=None if parent else "K-1")
        self.state("child", p, "lib", "--folder", c)
        self.state("child", c, "S-1", "--folder", piece)
        self.state("set", p, "--stage", "BUILD", "--next", "6.6.8: children build")
        self.state("set", c, "--stage", "SLICES", "--next", "Slices S-1 to S-3")
        self.state("set", piece, "--stage", "REVIEW", "--next", "x")
        (piece / "esc-3.md").write_text("# Escalation: REVIEW-LIMIT\n")
        self.state("wait", piece, "esc-3.md")
        self.term()
        line = f"TEMPO WAITING: W-1-s1 REVIEW {(piece / 'esc-3.md').as_posix()}"
        tempo_fleet.tick(self.record(terminal="t1", repo=str(ws), cwd=str(ws), task="W-1", task_dir=str(p)))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        os.chdir(ws)
        self.assertIn(line, self.fleet("status", "K-1"))
        self.assertIn(line, self.fleet("status", "--watch", "--max", "0.1").splitlines())
        with mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.cmd_answer(mock.Mock(key="K-1", text=["take", "b"]))
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume W-1 take b"]])
        # a dropped child hides its whole subtree
        st = tempo_state.read(p)
        st["children"]["lib"]["dropped"] = True
        self.assertEqual((tempo_fleet.child_states(st), tempo_fleet.asked(st)), ([], None))

    def test_a_headless_split_worker_drops_the_answer_once_its_question_is_gone(self):
        parent = self.task("K-1")
        piece = self.repo / ".tempo" / "T-001-s1"
        self.state("init", piece, "--task", "T-001-s1", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", "--parent", parent)
        self.state("child", parent, "S-1", "--folder", piece)
        self.state("set", parent, "--stage", "SLICES", "--next", "Slices S-1 to S-3")
        (piece / "esc-3.md").write_text("# Escalation: REVIEW-LIMIT\n")
        self.state("wait", piece, "esc-3.md")
        q = tempo_fleet.asked(tempo_state.read(parent))
        self.record(backend="headless", task="T-001", task_dir=str(parent), runs=[{"start": time.time() - 5}],
                    answered=q, answer="take b", answer_at=time.time(), answer_next="Slices S-1 to S-3")

        def step():
            with mock.patch.object(tempo_fleet.Headless, "probe", return_value={"alive": True, "status": "working"}):
                tempo_fleet.tick(tempo_fleet.load("K-1"))
            return tempo_fleet.load("K-1")

        self.assertEqual(step()["answered"], q)
        self.assertIn("answer sent", self.fleet("status", "K-1"))
        state_seed.break_state(parent)  # a state that cannot be read says nothing about the question
        self.assertEqual(step()["answered"], q)
        state_seed.mend_state(parent)
        self.state("wait", piece, "--clear")
        self.assertIsNone(step()["answered"])
        out = self.fleet("status", "K-1")
        self.assertNotIn("answer sent", out)
        self.assertTrue(out.splitlines()[0].endswith("Slices S-1 to S-3"), out)

    def test_a_resume_routes_the_words_to_a_waiting_task_at_every_level(self):
        resume = (PLUGIN / "commands" / "resume.md").read_text().splitlines()
        step = next(x for x in resume if x.startswith("6.1 Children."))
        self.assertIn("at every level", step)
        self.assertIn("the one waiting task at any level", step)

    def test_a_limit_reset_never_wakes_a_worker_being_stopped(self):
        self.term()
        d = self.task("K-1")
        stale = self.record(terminal="t1", status="LIMIT", limit_until=time.time() - 1, task="T-001", task_dir=str(d))
        tempo_fleet.update("K-1", stop=True)
        tempo_fleet.tick(stale)
        self.assertEqual((self.hc()["sent"], tempo_fleet.load("K-1")["status"]), ([], "LIMIT"))
        # nor one whose status your words changed meanwhile, on your own resume (by_you) either
        tempo_fleet.update("K-1", stop=None, status="RELAUNCH", pending="/tempo:resume T-001 go")
        tempo_fleet.tick({**stale, "by_you": True})
        rec = tempo_fleet.load("K-1")
        self.assertEqual((self.hc()["sent"], rec["status"], rec["pending"]), ([], "RELAUNCH", "/tempo:resume T-001 go"))

    def test_an_hc_launch_that_failed_leaves_no_supervisor_spinning(self):
        rec = self.record(status="STARTING", runs=[])
        with mock.patch.object(tempo_fleet.Hc, "launch", side_effect=tempo_fleet.NotStarted("hc run failed: boom")):
            tempo_fleet.launch(rec)
        rec = tempo_fleet.load("K-1")
        self.assertEqual((rec["status"], rec.get("terminal")), ("STALLED", None))
        self.assertIsNone(tempo_fleet.tick(rec))  # no KeyError, no poll: the supervisor ends
        self.assertIn("launch failed", tempo_fleet.load("K-1")["reason"])
        tempo_fleet.update("K-1", status="RUNNING")  # an old record in another status without a session
        self.assertIsNone(tempo_fleet.tick(tempo_fleet.load("K-1")))
        self.assertEqual(tempo_fleet.load("K-1")["status"], "STALLED")


class MachineCap(Base):
    """#309: the optional machine-wide cap counts every repo's fleet workers and hand-started TEMPO sessions."""

    def setUp(self):
        super().setUp()
        self.other = self.tmp / "other-project"
        subprocess.run(["git", "init", "-q", str(self.other)], check=True)
        self.sessions = self.tmp / "cache" / "sessions"

    def cap_machine(self, value):
        (self.tmp / "machine.json").write_text(json.dumps({"max_sessions": value}))

    def hand(self, tid, **kw):
        return hand_session(self, self.sessions, tid, **kw)

    def theirs(self, key="B-1", **fields):
        return self.record(key, repo=str(self.other), cwd=str(self.other),
                           **{"status": "PAUSED", "cap": 5, **fields})

    def why(self):
        return tempo_fleet.slot_wait(self.record("Q-1", status="QUEUED"))

    def test_every_repos_workers_and_hand_sessions_fill_the_machine_cap(self):
        self.theirs()
        hand = self.hand("T-HAND")
        self.cap_machine(2)
        self.assertEqual(self.why(), "slot: 2 of 2 sessions running (B-1, T-HAND), machine-wide limit")
        hand.end()
        self.assertIsNone(self.why())

    def test_without_the_cap_nothing_on_the_machine_holds_a_start_back(self):
        for i in range(5):
            self.theirs(f"B-{i}")
        self.hand("T-HAND")
        self.assertIsNone(self.why())
        for off in (None, 0):
            self.cap_machine(off)
            self.assertIsNone(self.why(), off)
        (self.tmp / "machine.json").write_text("{}")
        self.assertIsNone(self.why())

    def test_an_invalid_cap_warns_and_applies_none(self):
        self.theirs()
        for text in ('{"max_sessions": true}', '{"max_sessions": false}', '{"max_sessions": -1}',
                     '{"max_sessions": "2"}', '{"max_sessions": 1.5}', '[1]', "not json"):
            (self.tmp / "machine.json").write_text(text)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertIsNone(self.why(), text)
            self.assertIn(f"WARN: {self.tmp / 'machine.json'}: max_sessions must be a whole number of 1 or more; "
                          "no machine-wide cap", err.getvalue(), text)

    def test_the_machine_file_is_found_under_xdg_and_home(self):
        with mock.patch.dict(os.environ, {"TEMPO_MACHINE_FILE": "", "XDG_CONFIG_HOME": str(self.tmp / "xdg"),
                                          "HOME": str(self.tmp / "home")}):
            for where in (self.tmp / "xdg", None):
                if where is None:
                    os.environ["XDG_CONFIG_HOME"] = ""
                    where = self.tmp / "home" / ".config"
                (where / "tempo").mkdir(parents=True)
                (where / "tempo" / "machine.json").write_text('{"max_sessions": 7}')
                self.assertEqual(tempo_procs.machine_cap(), 7, where)

    def test_a_fleet_worker_counts_once_though_its_session_lists_its_task(self):
        self.theirs()
        self.hand("T-W", fleet="B-1")
        self.cap_machine(2)
        self.assertIsNone(self.why())

    def test_a_task_resumed_by_hand_counts_while_its_worker_holds_no_slot(self):
        self.cap_machine(1)
        self.hand("T-X", fleet="B-1")
        for status in ("QUEUED", "WAITING", "STALLED", "LIMIT", "CI-WAIT"):
            with self.subTest(status):
                self.theirs(status=status)
                self.assertEqual(self.why(), "slot: 1 of 1 sessions running (T-X), machine-wide limit")
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        self.theirs(status="STARTING", supervisor_pid=dead.pid, terminal=None)  # orphaned, its worker ended
        self.assertEqual(self.why(), "slot: 1 of 1 sessions running (T-X), machine-wide limit")

    def test_a_record_that_holds_a_slot_counts_its_task_once(self):
        self.cap_machine(2)
        self.hand("T-X", fleet="B-1")
        for status in ("PAUSED", "STARTING", "RUNNING", "RELAUNCH", "BLOCKED"):
            with self.subTest(status), mock.patch.object(tempo_fleet, "sup_alive", lambda r: True):
                self.theirs(status=status)
                self.assertIsNone(self.why())

    HOLDS = ("STARTING", "RUNNING", "RELAUNCH", "BLOCKED", "PAUSED")
    NO_SLOT = ("QUEUED", "WAITING", "STALLED", "LIMIT", "CI-WAIT")

    def by_status(self, no_slot_name, **session):
        """One session on the task of B-1 (`fleet: B-1`), B-1 in each status: who the machine count names.
        `no_slot_name`: the name while B-1 holds no slot (None: nobody)."""
        self.cap_machine(1)
        self.hand("T-X", fleet="B-1", **session)
        for status in (*self.HOLDS, *self.NO_SLOT, "DONE", "FAILED", "ABORTED", None):
            with self.subTest(status), mock.patch.object(tempo_fleet, "sup_alive", lambda r: True):
                if status:
                    self.theirs(status=status)
                else:
                    state_seed.drop_record("fleet", "B-1")
                name = "B-1" if status in self.HOLDS else no_slot_name if status in self.NO_SLOT else "T-X"
                self.assertEqual(self.why(), name and f"slot: 1 of 1 sessions running ({name}), machine-wide limit")

    def test_a_workers_own_session_by_status_with_no_environment(self):
        with no_environment():
            self.by_status(None, args=worker_args("B-1"))

    def test_a_workers_own_session_by_status_with_the_environment_only(self):
        self.by_status(None, env={"TEMPO_FLEET": "B-1"})

    def test_a_hand_session_by_status_with_no_environment(self):
        with no_environment():
            self.by_status("T-X")

    def test_a_worker_at_a_limit_does_not_wait_for_its_own_open_session(self):
        self.cap_machine(1)
        self.hand("T-X", fleet="B-1", args=worker_args("B-1"))
        with no_environment():
            self.assertIsNone(tempo_fleet.slot_wait(self.theirs(status="LIMIT")))

    def test_a_prompt_that_quotes_the_workers_name_is_a_hand_session(self):
        self.theirs(status="WAITING")
        self.hand("T-X", args=("why does --name tempo-fleet B-1 wait",))
        with no_environment():
            self.assertEqual(tempo_procs.hand_sessions(), ["T-X"])

    def test_a_windows_row_names_its_worker_on_the_command_line(self):
        self.theirs(status="WAITING")
        command = ('claude -p go --session-id 0c0ffee0-1111-2222-3333-444455556666 --name "tempo-fleet B-1" '
                   '--settings {}')
        row = tempo_procs._parse_win(f"41\t1\t1024\t0\tC:\\claude.exe\t{command}", 0.0)[41]
        self.assertTrue(tempo_procs._is_worker(row))

    def test_the_command_line_of_worker_argv_gives_the_records_key(self):
        rec = self.theirs("AV-1.2", session_id=str(uuid.uuid4()))
        argv = tempo_fleet.worker_argv(rec, "go", True)
        for line in (" ".join(argv), subprocess.list2cmdline(argv)):
            self.assertEqual(tempo_procs.FLEET_ARGV_RE.findall(line), ["AV-1.2"], line)

    def test_the_session_of_a_worker_with_no_slot_does_not_count(self):
        self.cap_machine(1)
        self.hand("T-W", fleet="B-1", env={"TEMPO_FLEET": "B-1"})
        for status in ("WAITING", "STALLED", "LIMIT", "CI-WAIT"):
            with self.subTest(status):
                self.theirs(status=status)
                self.assertIsNone(self.why())

    def test_a_fleet_worker_that_resumed_tasks_without_its_key_counts_once(self):
        # `claim` said EXISTS: no `init` wrote the fleet key; the worker's own environment names its record
        self.theirs("B-1")
        self.theirs("B-OLD", status="DONE")
        worker = self.hand("T-HANDMADE", env={"TEMPO_FLEET": "B-1"})
        other = self.hand("T-OTHER", fleet="B-OLD")
        listed = [str(worker.folder), str(other.folder)]
        other.end()
        state_seed.seed_session(worker.pid, listed, cache=self.sessions.parent)
        self.cap_machine(2)
        self.assertIsNone(self.why())

    def test_a_session_whose_environment_names_an_ended_or_gone_worker_counts(self):
        self.theirs("B-1", status="DONE")
        self.hand("T-ENDED", env={"TEMPO_FLEET": "B-1"})
        self.hand("T-GONE", env={"TEMPO_FLEET": "B-9"})
        self.assertCountEqual(tempo_procs.hand_sessions(), ["T-ENDED", "T-GONE"])

    def test_a_task_of_an_ended_or_gone_fleet_record_counts_as_resumed_by_hand(self):
        self.theirs("B-1", status="DONE")
        self.hand("T-OLD", fleet="B-1")
        self.hand("T-GONE", fleet="B-9")
        self.cap_machine(2)
        self.assertRegex(self.why(), r"slot: 2 of 2 sessions running \((T-OLD, T-GONE|T-GONE, T-OLD)\), machine-wide limit")

    def test_a_session_is_named_by_its_top_task(self):
        hand = self.hand("T-TOP")
        child = self.hand("T-CHILD", parent=str(hand.folder))
        listed = next(s["dirs"] for s in tempo_state.sessions() if s["pid"] == child.pid)
        child.end()
        state_seed.seed_session(hand.pid, [hand.folder, *listed], cache=self.sessions.parent)
        self.assertEqual(tempo_procs.hand_sessions(), ["T-TOP"])

    def test_an_ended_session_does_not_count(self):
        self.cap_machine(1)
        self.hand("T-HAND").end()
        self.assertIsNone(self.why())

    def test_a_process_that_is_no_longer_claude_does_not_count(self):
        self.cap_machine(1)
        self.hand("T-HAND", exe="editor")
        self.assertIsNone(self.why())

    def test_a_session_whose_tasks_all_ended_does_not_count(self):
        self.cap_machine(1)
        for status in ("DONE", "FAILED", "ABORTED", "DROPPED"):
            self.hand(f"T-{status}", status=status)
        self.assertIsNone(self.why())

    def test_a_session_whose_task_waits_on_ci_does_not_count(self):
        self.cap_machine(1)
        self.hand("T-CI", stage="CI-WAIT")
        self.assertIsNone(self.why())

    def test_the_repo_limit_is_named_before_the_machine_limit(self):
        self.record("K-2", status="PAUSED")
        self.cap_machine(1)
        self.assertEqual(tempo_fleet.slot_wait(self.record("Q-1", status="QUEUED", cap=1)),
                         "slot: 1 of 1 tasks running (K-2), repo limit")

    def test_start_queues_on_the_machine_cap_and_runs_once_the_hand_session_ends(self):
        self.cap_machine(1)
        hand = self.hand("T-HAND")
        self.fleet("start", "K-1", "--repo", self.repo, "--", "add a thing")
        self.assertIn("slot: 1 of 1 sessions running (T-HAND), machine-wide limit", self.fleet("status"))
        hand.end()
        self.until("K-1", {"RUNNING"})

if __name__ == "__main__":
    unittest.main()
