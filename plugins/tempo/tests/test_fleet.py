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
import _skill  # noqa: E402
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
        if a[i] in ("--name", "--cwd", "--parent"):
            opts[a[i]] = a[i + 1]; i += 2
        elif a[i] == "--label":
            k, v = a[i + 1].split("=", 1); labels[k] = v; i += 2
        else:
            opts[a[i]] = True; i += 1
    t = "t%d" % s["next"]; s["next"] += 1
    s["terms"][t] = {"address": t, "name": opts.get("--name"), "cwd": opts.get("--cwd"), "labels": labels,
                     "argv": a[i + 1:], "opts": sorted(opts), "parent": opts.get("--parent"), "state": "live", "status": "working", "turn": 1, "screen": ""}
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
        tabs = [{"id": "tb1", "terminals": [{"terminal": v["terminal"]}] if v["terminal"] else []}]
        if v.get("extra"):
            tabs.append({"id": "tb2", "terminals": [{"terminal": x} for x in v["extra"]]})
        out.append({"id": sp, "name": v["name"], "tabs": tabs})
    # a terminal labelled with a space id the window does not know is a space of its own, as Herdr shows it
    hf = os.path.join(d, "hc.json")
    for t, v in (json.load(open(hf))["terms"] if os.path.exists(hf) else {}).items():
        sp = (v.get("labels") or {}).get("herdr.space")
        if sp and sp not in s["spaces"] and v.get("state") == "live":
            out.append({"id": sp, "name": "repo", "tabs": [{"id": "adopt", "terminals": [{"terminal": t}]}]})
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
if a[:2] == ["do", "space.rename"]:
    o = json.loads(a[2])
    s.setdefault("renamed", {})[o["id"]] = o["name"]; dump(s, f); sys.exit(0)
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
if a[0] == "display-message":
    print(s["sessions"].get(target(), {}).get("pid", "")); sys.exit(0)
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
                                           "ENABLE_CLAUDEAI_MCP_SERVERS", "CLAUDE_CODE_DISABLE_ADVISOR_TOOL",
                                           "TEMPO_FLEET_ADMITTED")}}) + "\n")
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

NO_WATCHER = (f"NOTIFY: no fleet watcher runs: start it now {tempo_fleet.ARM}: "
              f"{shlex.join([sys.executable, str(SCRIPTS / 'tempo_fleet.py'), 'status', '--wait'])}")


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
        self.bin = self.tmp / "bin"
        shutil.copytree(self._bin, self.bin)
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
                    "TEMPO_FLEET_POLL": "0.05", "TEMPO_FLEET_LIMIT_MARGIN": "0", "TEMPO_FLEET_CI_MAX": "5",
                    "CLAUDE_CONFIG_DIR": str(self.tmp / "claude-home"),
                    # a calm fake machine: no test reads this machine's load, which would queue its workers
                    "TEMPO_CAMPAIGN_MACHINE": str(self.tmp / "signals.json")}
        self.signals()
        for k in ("TEMPO_FLEET", "TEMPO_FLEET_ADMITTED", "TEMPO_FLEET_NOTIFY", "TEMPO_NOTIFY_SYNC", "TEMPO_NOTIFY_NOW",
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

    def signals(self, **signals):
        """What the fake machine says (tempo_machine.machine); a signal not given holds nothing."""
        put(self.tmp / "signals.json", json.dumps(signals))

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
            time.sleep(0.03)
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
            time.sleep(0.03)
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
               "fleet": {**tempo_fleet.DEFAULTS, "limit_wait_minutes": 0}, "cap": 3,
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

    def test_a_question_whose_answer_was_not_used_is_sent_once_more(self):
        d, rec = self.held_worker(watched=False)
        self.terminal()
        for ladder in (False, True):  # True: its 15 minute reminder went out too
            with self.subTest(ladder=ladder):
                self.state("wait", d, "--clear")
                self.state("wait", d, "esc-1.md")
                before = len(self.pushes())
                rec = tempo_fleet.tell(tempo_fleet.update("K-1", status="WAITING", notified=None),
                                       "WAITING", "the question")
                self.assertEqual(len(self.pushes()), before + 1)
                if ladder:
                    tempo_state.change_record("wait", str(d), lambda led: led["steps"].update({"15": led["steps"]["alert"]}))
                tempo_fleet.wake(rec, "take a", by_you=True)
                for seconds in (60, 130, 200):
                    hc = json.loads((self.fake / "hc.json").read_text())
                    hc["terms"]["t1"]["status"] = "idle"
                    put(self.fake / "hc.json", json.dumps(hc))
                    later = time.time() + seconds
                    with mock.patch.object(tempo_fleet, "now", lambda: later):
                        tempo_fleet.tick(tempo_fleet.load("K-1"))
                    self.assertEqual(len(self.pushes()), before + (1 if seconds == 60 else 2), seconds)
                self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")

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

    def waiting(self, d):
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        return d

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
        skill = _skill.orchestrator()
        step = next(x for x in skill.splitlines() if x.startswith("3.1 IF the AskUserQuestion tool is available"))
        self.assertIn("fleet", step.lower(), step)
        resume = (PLUGIN / "commands" / "resume.md").read_text()
        reshow = next(x for x in resume.splitlines() if "show me the open escalation's question" in x)
        self.assertIn("fleet", reshow.lower(), reshow)

    def test_a_fleet_worker_text_never_opens_the_dialog(self):
        skill = _skill.orchestrator()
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
        skill = _skill.orchestrator()
        step = next(x for x in skill.splitlines() if x.startswith("3.1 IF the AskUserQuestion tool is available"))
        for word in ("after the message", "same turn", "end the turn"):
            self.assertIn(word, step)

    def test_the_dialog_question_itself_holds_the_waiting_line_and_the_recommendation(self):
        # #249: the model does not reliably write the message as its own text, and a dialog covers it anyway
        resume = (PLUGIN / "commands" / "resume.md").read_text()
        reshow = next(x for x in resume.splitlines() if "as orchestrator 4.2 step 3 says" in x)
        skill = _skill.orchestrator()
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
        def below(key, repo, **state):
            d = repo / ".tempo" / key
            state_seed.seed_task(d.parent, key, {"status": "DONE", "stage": "DONE", "task_branch": f"feat/{key}",
                                                 "pr": f"https://github.com/o/r/pull/{key[-1]}", **state})
            self.record(key=key, task=key, task_dir=str(d), repo=str(repo), cwd=str(repo))
        below("A-1", self.repo)
        below("A-2", self.repo)
        other = self.tmp / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        below("Z-3", other)
        below("W-4", self.repo, flow="WORKSPACE")
        rec = self.record(key="B-2", lane="M", after=["A-1"], stack_on="A-1", request="add b")  # as 0.54.0 wrote it
        msg = tempo_fleet.first_message(rec)
        self.assertTrue(msg.startswith("/tempo:feature --auto --no-explain --lane M --needs feat/A-1 add b Fleet note: It builds "
                                       "on fleet task A-1"), msg)
        rec = self.record(key="B-3", stack_on="A-1", stacks_on=["A-1", "A-2", "Z-3", "W-4"], after=["A-1", "A-2", "Z-3", "W-4"])
        msg = tempo_fleet.first_message(rec)
        self.assertIn(" --needs feat/A-1,feat/A-2 add a thing", msg)
        self.assertIn("needs the change of fleet task Z-3 (https://github.com/o/r/pull/3), which this checkout may not hold yet: "
                      'write "Depends on <that PR>" in the PR text.', msg)
        self.assertIn("needs the change of fleet task W-4", msg)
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

    def test_a_merged_ticket_stops_a_build_and_not_a_plan(self):
        with mock.patch.object(tempo_procs, "landed", lambda repo, *items: ({items[0].split("=")[0]: "merged (PR u1)"}, [])):
            self.assertIn("ticket already merged:", self.fleet("start", "K-1", "--repo", self.repo, "--", "x", code=1))
            self.fleet("start", "K-1", "--repo", self.repo, "--flow", "plan", "--", "x")
            self.fleet("start", "K-2", "--repo", self.repo, "--plan-only", "--", "x")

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

    def in_a_space(self, *extra, terms=("t1",)):
        """K-1 in the space sp1, with no supervisor: nothing else looks at it while the test runs."""
        self.herdr_up(spaces={"sp1": {"name": "tempo: K-1", "terminal": "t1", "args": {}, "extra": list(extra)}})
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {t: {
            "address": t, "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 1, "screen": ""} for t in terms}}))
        self.record(terminal="t1", space="sp1", name="tempo: K-1")

    def test_ending_a_worker_whose_space_holds_another_tab_leaves_the_space_open(self):
        self.in_a_space("t9")  # a shell the user opened beside the worker
        self.fleet("stop", "K-1")
        self.assertNotIn("t1", self.hc()["terms"])  # the worker's terminal ends
        self.assertEqual(self.herdr()["closed"], [])  # the space and the user's tab stay

    def test_a_worker_whose_terminal_is_gone_still_has_its_space_closed(self):
        self.in_a_space(terms=())
        self.fleet("stop", "K-1")
        self.assertEqual(self.herdr()["closed"], ["sp1"])  # else a relaunch would open a second space of that name


class Helpers(Base):
    """#376: a worker started from a herdr terminal is that terminal's helper (`hc run --parent`), and still has its
    own space."""

    def launcher(self, state="live", up=True):
        if up:
            self.herdr_up()
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {}, "state": state, "status": "working", "turn": 1, "screen": ""}}}))
        self.env["HC_TERMINAL_ID"] = os.environ["HC_TERMINAL_ID"] = "t1"

    def start(self):
        out = self.fleet("start", "PD-1", "--repo", self.repo, "--", "add a thing")
        self.assertIn("PD-1  RUNNING", out)
        rec = tempo_fleet.load("PD-1")
        return out, rec, self.hc()["terms"][rec["terminal"]]

    def test_the_worker_is_the_launchers_helper_in_a_space_of_its_own(self):
        self.launcher()
        _, rec, t = self.start()
        self.assertEqual((rec["parent_terminal"], t["parent"]), ("t1", "t1"))
        self.assertTrue({"--outlive-parent", "--no-notify", "--bg"} <= set(t["opts"]))
        self.assertNotIn("--no-parent", t["opts"])
        self.assertEqual(t["labels"]["tempo-fleet"], "PD-1")
        self.assertEqual(rec["space"], t["labels"]["herdr.space"])
        self.assertEqual(rec["space"], t["labels"]["tempo-fleet-space"])
        if os.name != "nt":  # through the login shell, as space.new runs it
            self.assertEqual((t["argv"][1], t["argv"][4], t["argv"][5]), ("-lic", "env", "TEMPO_FLEET=PD-1"))
        self.assertEqual(self.herdr()["renamed"], {rec["space"]: "tempo: PD-1"})
        self.assertEqual(self.herdr()["spaces"], {})  # space.new, which takes no parent, is not used
        self.fleet("stop", "PD-1")
        self.assertEqual(self.herdr()["closed"], [rec["space"]])

    def test_with_the_window_closed_it_is_still_a_helper_and_labelled_for_its_space(self):
        self.launcher(up=False)
        out, rec, t = self.start()
        self.assertEqual(t["parent"], "t1")
        self.assertIn("herdr.space", t["labels"])  # Herdr's kill of the launcher stops at a labelled helper
        self.assertIsNone(rec.get("space"))
        self.assertIn(f"hc attach {rec['terminal']}", out)

    def test_without_herdr_app_the_helper_is_still_labelled(self):
        self.launcher(up=False)
        with mock.patch.object(tempo_fleet.tempo_os, "which", lambda n: None if n == "herdr-app" else shutil.which(n)):
            got = tempo_fleet.Hc().launch(self.record(key="PD-2", parent_terminal="t1"), ["claude"], {})
        t = self.hc()["terms"][got["terminal"]]
        self.assertEqual(t["parent"], "t1")
        self.assertIn("herdr.space", t["labels"])
        self.assertIsNone(got["space"])

    def test_a_helper_found_after_a_launch_that_was_not_recorded_gets_its_space_named(self):
        self.launcher()
        s = self.hc()
        s["terms"]["t5"] = {"address": "t5", "state": "live", "status": "working", "turn": 1, "screen": "", "labels": {
            "tempo-fleet": "K-1", "tempo-fleet-run": "run1", "herdr.space": "spX", "tempo-fleet-space": "spX"}}
        put(self.fake / "hc.json", json.dumps(s))
        kind, got = tempo_fleet.Hc().look(self.record())
        self.assertEqual((kind, got["space"], got["name"]), ("found", "spX", "tempo: K-1"))
        self.assertEqual(self.herdr()["renamed"], {"spX": "tempo: K-1"})

    def test_the_login_shell_wraps_a_command_as_its_syntax_needs(self):
        if os.name == "nt":
            self.skipTest("POSIX only")
        import pwd
        for shell, ran, script in (("/x/fish", "/x/fish", "command $argv[2..]; exec $argv[1] -li"),
                                   ("/bin/zsh", "/bin/zsh", '"$@"; exec "$0" -li'),
                                   ("/x/nu", "/bin/sh", '"$@"; exec "$0" -li')):
            with mock.patch.object(pwd, "getpwuid", lambda _: mock.Mock(pw_shell=shell)):
                self.assertEqual(tempo_fleet.in_login_shell(["a b", "c"]), [ran, "-lic", script, ran, "a b", "c"])

    def test_a_launcher_that_is_not_live_is_no_parent(self):
        self.launcher(state="finished")
        _, rec, t = self.start()
        self.assertIsNone(t.get("parent"))
        self.assertEqual(rec["space"], "sp1")  # the space made as for any other caller

    def test_a_relaunch_from_another_terminal_keeps_the_launcher(self):
        self.launcher()
        s = self.hc()
        s["terms"]["t9"] = dict(s["terms"]["t1"], address="t9")
        put(self.fake / "hc.json", json.dumps(s))
        os.environ["HC_TERMINAL_ID"] = "t9"
        self.assertEqual(tempo_fleet.Hc.parent_of({"parent_terminal": "t1"}), "t1")
        self.assertEqual(tempo_fleet.Hc.parent_of({"parent_terminal": "gone"}), "t9")
        self.assertEqual(tempo_fleet.Hc.parent_of({}), "t9")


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
        return None if rec.get("terminal") in self.ended else {"state": "live"}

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

    def test_words_that_come_in_while_a_failed_launch_is_looked_for_start_the_next_run(self):
        def look(backend, rec):  # the command had read the record before the launch began
            if tempo_fleet.load("K-1")["status"] == "STARTING":
                tempo_fleet.wake({**rec, "terminal": None}, "NEW WORDS")
            return "none", None

        d = self.task("K-1")
        for error in (tempo_fleet.NotStarted("refused"), RuntimeError("timed out")):
            with self.subTest(type(error).__name__):
                rec = self.record(status="RELAUNCH", task="T-001", task_dir=str(d))
                with mock.patch.object(FakeBackend, "launch", side_effect=error), \
                        mock.patch.object(FakeBackend, "look", look), mock.patch.object(tempo_fleet, "tell") as told:
                    rec = tempo_fleet.launch(rec, "/tempo:resume T-001 OLD")
                    if rec["launching"]:  # a time-out: looked for until the mark is old
                        tempo_fleet.update("K-1", launching={**rec["launching"], "at": time.time() - 400})
                        self.look_at()
                rec = tempo_fleet.load("K-1")
                self.assertEqual((rec["status"], rec["pending"], rec["launching"], told.call_count),
                                 ("RELAUNCH", "/tempo:resume T-001 NEW WORDS", None, 0))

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

    def answered_and_unrecorded(self):
        """The run that was to take the answer to the open question left no session, and the task is as it was."""
        d = self.unrecorded()
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        state_seed.set_written(d, time.time() - 500)
        rec = tempo_fleet.update("K-1", task="T-001", task_dir=str(d), answer="take a",
                                 pending="/tempo:resume T-001 take a")
        tempo_fleet.update("K-1", answered=tempo_fleet.asked(tempo_fleet.task_state(rec)))

    def test_an_answer_no_session_heard_starts_a_new_one(self):
        self.answered_and_unrecorded()
        seen = []
        with mock.patch.object(FakeBackend, "launch", lambda self, rec, argv, env: seen.append(argv) or
                               {"terminal": "t9", "name": "n"}):
            _, rec = self.look_at()
        argv = seen[0]
        self.assertEqual((argv[1], "--resume" in argv, argv[argv.index("--session-id") + 1]),
                         ("/tempo:resume T-001 take a", False, rec["session_id"]))
        self.assertNotEqual(rec["session_id"], "sid-1")

    def test_words_given_during_the_look_are_kept_and_start_the_next_run(self):
        for found in ("none", "unknown"):
            with self.subTest(found):
                FakeBackend.reset()
                self.answered_and_unrecorded()
                tempo_fleet.update("K-1", status="STALLED", answered=None, answer=None, pending=None)

                def look(backend, rec):
                    if tempo_fleet.load("K-1")["status"] == "STALLED":
                        self.assertEqual(self.resume("take", "b")[0], 0)
                    return found, "no answer"

                with mock.patch.object(FakeBackend, "look", look):
                    got, rec = self.look_at()
                self.assertEqual((got, rec["status"], rec["pending"]), (0, "RELAUNCH", "/tempo:resume T-001 take b"))
                self.look_at()
                _, rec = self.look_at()
                self.assertEqual((rec["status"], len(FakeBackend.launched)), ("RUNNING", 1))
                self.assertIn("take b", rec["runs"][-1]["message"])
                shutil.rmtree(self.repo / ".tempo" / "T-001")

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

    def test_a_pr_wait_that_was_resumed_and_reported_again_is_closed(self):
        self.assertFalse(self.close(self.parked(answered="q")))
        self.assertTrue(self.close(self.parked(answered="q", reopened="q")))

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
        self.assertIn("may still run: no answer; look with look-it-up", rec["reason"])

    def test_stop_ends_the_session_it_finds(self):
        self.record(status="STARTING", launching=self.mark(), terminal=None)
        FakeBackend.found = ("found", {"terminal": "t5", "name": "n"})
        with contextlib.redirect_stdout(io.StringIO()):
            tempo_fleet.stop_one("K-1")
        self.assertEqual(FakeBackend.ended, ["t5"])
        self.assertNotIn("may still run", tempo_fleet.load("K-1")["reason"])

    def stop(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(tempo_fleet.stop_one("K-1"), 0)
        return out.getvalue().strip()

    def test_a_second_stop_looks_again(self):
        self.record(status="STARTING", launching=self.mark(), terminal=None)
        self.assertIn("ABORTED; a session started at", self.stop())
        self.assertIn("may still run", self.stop())  # too soon to say that none runs
        FakeBackend.found = ("found", {"terminal": "t5", "name": "n"})
        self.assertEqual(self.stop(), "STOP: K-1 already ABORTED; its session is closed")
        self.assertEqual((FakeBackend.ended, tempo_fleet.load("K-1")["reason"]), (["t5"], "stopped by you"))
        self.assertEqual(self.stop(), "STOP: K-1 already ABORTED")
        self.record(status="ABORTED", reason="stopped by you; a session may still run", ended=time.time() - 400)
        FakeBackend.found = ("none", None)
        self.assertEqual(self.stop(), "STOP: K-1 already ABORTED; no session of its run was found")

    def test_stop_waits_only_for_the_launch_of_the_live_supervisor(self):
        me = os.getpid()
        for case, more, waits in (("its own", {}, True), ("an earlier supervisor's", {"supervisor": 1}, False),
                                  ("a failed one", {"failed": "launch failed: x"}, False)):
            with self.subTest(case):
                FakeBackend.reset()
                self.record(status="STARTING", launching={**self.mark(), "supervisor": me, **more}, terminal=None,
                            supervisor_pid=me)
                over = []  # the supervisor recorded its launch and ended, or was killed

                def sleep(s):
                    over.append("waited")
                    tempo_fleet.update("K-1", launching=None, terminal="t9")

                with mock.patch.object(tempo_fleet, "sup_judged", lambda rec: not over), \
                        mock.patch.object(tempo_fleet.tempo_os, "kill", lambda *a, **k: over.append("killed")), \
                        mock.patch.object(tempo_fleet.tempo_os, "alive", lambda pid: not over), \
                        mock.patch.object(tempo_fleet.time, "sleep", sleep):
                    out = self.stop()
                self.assertEqual((over, FakeBackend.ended, "may still run" in out),
                                 (["waited"], ["t9"], False) if waits else (["killed"], [], True))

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
                            ({**own, 41: {"command": "claude --resume sid-7"},  # one you resumed by hand
                              42: {"command": "claude -p --session-id sid-7 --name tempo-fleet K-1 --settings {}"}},
                             ("found", {"terminal": "42", "pid": 42})),
                            ({**own, 41: {"command": "claude --resume sid-7"}}, ("none", None))):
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

    def look_after(self, seconds):
        """One supervisor look `seconds` from now, at a session whose turn ended."""
        self.set_hc("t1", status="done")
        later = time.time() + seconds
        with mock.patch.object(tempo_fleet, "now", lambda: later):
            tempo_fleet.tick(tempo_fleet.load("K-1"))
        return tempo_fleet.load("K-1")

    def test_an_answer_that_leaves_the_question_open_is_reported_once_and_can_be_sent_again(self):
        # #337: the words were swallowed, or the turn ended without using them
        self.held_worker()
        self.assertEqual(self.look_after(60)["status"], "RUNNING")
        seen = {}
        tempo_fleet.watch_step(seen, 0)
        rec = self.look_after(130)
        self.assertEqual(rec["status"], "WAITING")
        why = f"answer sent {tempo_fleet.hhmm(rec['answer_at'])}; the question is still open"
        self.assertTrue(rec["reason"].endswith(f"/esc-1.md ({why})"), rec["reason"])
        self.assertIn(why, "\n".join(tempo_fleet.watch_step(seen, 0)[0]))
        self.assertEqual(self.look_after(200)["reason"], rec["reason"])  # a later look says the same
        self.assertEqual(tempo_fleet.watch_step(seen, 0)[0], [])
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.main(["resume", "K-1"])
        self.assertEqual([m for _, m in self.hc()["sent"]], ["/tempo:resume T-001 take a"] * 2)
        rec = self.look_after(1)
        self.assertEqual((rec["status"], rec["reopened"], rec["not_taken"]), ("RUNNING", None, None))

    def test_a_refused_answer_is_reported_at_the_next_look_until_the_next_answer(self):
        d = self.held_worker()
        self.state("wait", d, "esc-1.md", "--refused", "only your own word counts")
        for _ in range(2):
            rec = self.look_after(1)
            self.assertEqual((rec["status"], rec["not_taken"]),
                             ("WAITING", "answer not taken: only your own word counts"))
            self.assertTrue(rec["reason"].endswith("/esc-1.md (answer not taken: only your own word counts)"))
        tempo_fleet.wake(rec, "take b", by_you=True)
        self.assertEqual((self.look_after(1)["status"], tempo_fleet.load("K-1")["not_taken"]), ("RUNNING", None))
        self.assertIn("answer sent", self.look_after(130)["not_taken"])  # the refusal was of the answer before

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

    def test_ci_wait_watches_every_open_pr_of_the_task(self):
        # orchestrator 3.12.1 step 0: one watch per OPEN PR; `--task` finds its checkout and files itself
        fake_ci = self.tmp / "fake_ci.py"
        fake_ci.write_text(
            "import json, os, sys, time\n"
            "a = sys.argv[1:]\n"
            "open(os.path.join(os.environ['FAKE'], 'ci-calls.jsonl'), 'a').write(json.dumps(a) + '\\n')\n"
            "if a[a.index('--pr') + 1].endswith('/3'):\n"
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
        next(e for e in st["prs"] if e["number"] == 3)["quiet"] = {"head": "a1", "base_red": ["lint"]}  # what its watch found
        self.assertEqual(tempo_fleet.ignored_checks(st, d), {"https://github.com/o/r/pull/7": [], "https://github.com/o/lib/pull/3": ["web"]})
        quiet = tempo_fleet.quiet_of(st)["https://github.com/o/lib/pull/3"]
        red = [{"name": "lint", "bucket": "fail"}]
        for head, word in (("a1", "green"), ("b2", "red")):  # a push makes what the watch saw an old answer
            with mock.patch.object(tempo_fleet.tempo_os, "which", lambda n: n), mock.patch.object(tempo_fleet.tempo_ci, "pr_checks", lambda *a, **k: red), \
                    mock.patch.object(tempo_fleet.tempo_ci, "pr_view", lambda *a, **k: {"state": "OPEN", "headRefOid": head}):
                self.assertEqual(tempo_fleet.pr_look("u", (), quiet)["ci"], word)
        rec = self.record(backend="headless", status="CI-WAIT", task_dir=str(d), runs=[{"start": 1, "end": 2}])
        woken = []
        with mock.patch.object(tempo_fleet, "CI_PY", fake_ci), \
                mock.patch.object(tempo_fleet, "wake", lambda r, words=None, only_from=None: woken.append(words)):
            started = time.time()
            self.assertEqual(tempo_fleet.ci_step(rec, st), 0)
        self.assertLess(time.time() - started, 30)  # the main PR's watch was stopped, not waited out
        self.assertEqual(woken, ["ci-verdict: PR https://github.com/o/lib/pull/3: RED: lint failed"])
        calls = sorted(json.loads(x) for x in (self.fake / "ci-calls.jsonl").read_text().splitlines())
        self.assertEqual(calls, [["watch", "--task", str(d), "--pr", u, "--max", "5", "--poll", "1"] for u in
                                 ("https://github.com/o/lib/pull/3", "https://github.com/o/r/pull/7")])  # the merged PR 4 is not watched

    def test_a_green_pr_wakes_the_worker_only_once_the_tasks_other_prs_are_green(self):
        fake_ci = self.tmp / "green_ci.py"
        fake_ci.write_text("import sys, time\nu = sys.argv[sys.argv.index('--pr') + 1]\n"
                           "time.sleep(0 if u.endswith('/3') else 0.6); print('GREEN: ' + u)\n")
        d = self.task("K-1")
        self.state("pr", d, "add", "https://github.com/o/lib/pull/3")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        rec = self.record(backend="headless", status="CI-WAIT", task_dir=str(d), runs=[{"start": 1, "end": 2}])
        woken = []
        with mock.patch.object(tempo_fleet, "CI_PY", fake_ci), \
                mock.patch.object(tempo_fleet, "wake", lambda r, words=None, only_from=None: woken.append(words)):
            tempo_fleet.ci_step(rec, tempo_state.read(d))
        lib, main = "https://github.com/o/lib/pull/3", "https://github.com/o/r/pull/7"
        self.assertEqual(woken, [f"ci-verdict: PR {main}: GREEN: {main} | PR {lib}: GREEN: {lib}"])
        # the library's GREEN got old while the main PR's checks ran: one more look finds the review that came since
        fake_ci.write_text("import os, sys, time\nu = sys.argv[sys.argv.index('--pr') + 1]\nf = os.path.join(os.environ['FAKE'], 'seen')\n"
                           "again = os.path.exists(f)\nif u.endswith('/3'): open(f, 'w').close()\nelse: time.sleep(1.5)\n"
                           "print(('REVIEW: ' if again and u.endswith('/3') else 'GREEN: ') + u)\n")
        woken.clear()
        tempo_fleet.update(rec["key"], status="CI-WAIT")
        with mock.patch.object(tempo_fleet, "CI_PY", fake_ci), mock.patch.object(tempo_fleet, "GREEN_FRESH_S", 0.7), \
                mock.patch.object(tempo_fleet, "wake", lambda r, words=None, only_from=None: woken.append(words)):
            tempo_fleet.ci_step(rec, tempo_state.read(d))
        self.assertEqual(woken, [f"ci-verdict: PR {lib}: REVIEW: {lib}"])

    def slow_red_ci(self, delay):
        fake_ci = self.tmp / "slow_ci.py"
        fake_ci.write_text(f"import time\ntime.sleep({delay}); print('RED: lint failed')\n")
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        st = tempo_state.read(d)
        rec = self.record(backend="headless", status="CI-WAIT", task="T-001", task_dir=str(d),
                          runs=[{"start": 1, "end": 2}])
        return fake_ci, rec, st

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

class Queue(Base):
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
        self.assertEqual(self.cli("stop", "K-1").strip(),
                         "STOP: K-1 already FAILED; its session is left open: hc attach t1")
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
    def test_stop_names_what_it_could_not_close(self):
        real = tempo_fleet.run

        def answer(part, code=127, out=""):
            """run(), with every call that matches `part` answered so."""
            return lambda cmd, *a, **k: (subprocess.CompletedProcess(cmd, code, out, "timed out")
                                         if re.search(part, " ".join(map(str, cmd))) else real(cmd, *a, **k))

        child = subprocess.Popen([PY, "-c", "import time; time.sleep(60)", "sid"], start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        labels = {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}
        tags = {"@tempo-fleet": "K-1", "@tempo-fleet-run": "run1"}
        for case, backend, herdr, broken, want in (
                ("kill fails", "hc", None, answer("^hc (kill|rm)", 1), "could not end the session, it may still run: it is still open"),
                ("a garbled reply", "hc", None, answer("^hc get", 0, "?"), "gave a reply that is not JSON"),
                ("tmux is silent", "tmux", None, answer("^tmux"), "tmux has-session K-1 did not answer"),
                ("ps is silent", "headless", None, answer("^ps -o"), f"kill process {child.pid}"),
                ("another tab", "hc", {"extra": ["t7"]}, real, 'space "tempo: K-1" stays open: it holds another terminal'),
                ("no list of spaces", "hc", {}, answer("herdr-app ls"), "the Herdr spaces could not be listed"),
                ("space.close fails", "hc", {}, answer("space.close"), 'its Herdr space "tempo: K-1" is still open')):
            with self.subTest(case):
                put(self.fake / "hc.json", json.dumps({"next": 9, "sent": [], "terms": {"t1": {
                    "address": "t1", "labels": labels, "state": "live", "status": "idle", "turn": 1, "screen": ""}}}))
                put(self.fake / "tmux.json", json.dumps({"sent": [], "sessions": {"K-1": {"opts": tags, "screen": ""}}}))
                self.herdr_up(spaces={"sp1": {"name": "tempo: K-1", "terminal": "t1", **(herdr or {})}})
                self.record(backend=backend, terminal={"hc": "t1", "tmux": "K-1"}.get(backend, str(child.pid)),
                            pid=child.pid if backend == "headless" else None, name="tempo: K-1",
                            space="sp1" if herdr is not None else None)
                with mock.patch.object(tempo_fleet, "run", broken), mock.patch.object(tempo_fleet.time, "sleep"):
                    out = self.fleet("stop", "K-1")
                self.assertIn("STOP: K-1 ABORTED; ", out)
                self.assertIn(want, out)
                self.assertIn(want, tempo_fleet.load("K-1")["reason"])
                if "extra" not in (herdr or {}) and backend != "headless":
                    self.assertEqual(self.fleet("stop", "K-1").strip(),
                                     "STOP: K-1 already ABORTED; its session is closed")
        self.assertIn("STOP: no worker is live", self.fleet("stop", "--all"))

    def unrecorded(self):
        """A worker whose launch was never recorded: its terminal t1 runs in the space sp1."""
        put(self.fake / "hc.json", json.dumps({"next": 9, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 1, "screen": ""}}}))
        self.herdr_up(spaces={"sp1": {"name": "tempo: K-1", "terminal": "t1"}})
        self.record(status="STARTING", terminal=None,
                    launching={"at": time.time(), "step": "run", "back": "QUEUED", "supervisor": 1})

    def failing(self, part, times=10 ** 6):
        """run(), whose first `times` calls that match `part` time out."""
        real, left = tempo_fleet.run, [times]

        def run(cmd, *a, **k):
            if re.search(part, " ".join(map(str, cmd))) and left[0]:
                left[0] -= 1
                return subprocess.CompletedProcess(cmd, 127, "", "timed out")
            return real(cmd, *a, **k)

        return mock.patch.object(tempo_fleet, "run", run)

    def test_a_space_that_a_stop_of_an_unrecorded_run_left_open_is_closed_by_the_next_one(self):
        still = 'its Herdr space "tempo: K-1" is still open'
        for part, unlisted, says in (("space.close", 0, still), ("space.close", 1, still),
                                     ("herdr-app ls", 0, 'could not be listed: its space "tempo: K-1" may still be open')):
            with self.subTest(part, unlisted=unlisted):
                self.unrecorded()
                with self.failing(part), self.failing("herdr-app ls", times=unlisted), \
                        mock.patch.object(tempo_fleet.time, "sleep"):
                    self.assertIn(says, self.fleet("stop", "K-1"))
                self.assertEqual((self.hc()["terms"], self.herdr()["closed"]), ({}, []))
                self.set_herdr(spaces={"sp1": {"name": "tempo: K-1", "terminal": None}})  # its terminal has ended
                tempo_fleet.update("K-1", ended=time.time() - 400)
                self.assertEqual(self.fleet("stop", "K-1").strip(),
                                 "STOP: K-1 already ABORTED; its session is closed")
                self.assertEqual((self.herdr()["closed"], tempo_fleet.load("K-1")["reason"]),
                                 (["sp1"], "stopped by you"))

    def test_one_failed_list_of_spaces_leaves_no_space_open(self):
        self.unrecorded()
        with self.failing("herdr-app ls", times=1):
            self.assertEqual(self.fleet("stop", "K-1").strip(), "STOP: K-1 ABORTED")
        self.assertEqual(self.herdr()["closed"], ["sp1"])

    def test_a_space_the_supervisor_could_not_read_is_closed_by_the_first_stop(self):
        self.unrecorded()
        rec = tempo_fleet.load("K-1")
        with self.failing("herdr-app ls", times=1):
            kind, got = tempo_fleet.backend_of(rec).look(rec)
        self.assertEqual((kind, got.get("space"), got.get("space_unread")), ("found", None, True))
        cur = dict(rec)
        tempo_fleet._record_launch(cur, got, rec.get("session_id"), "m")  # as the supervisor's own look does
        tempo_fleet.update("K-1", **{k: v for k, v in cur.items() if k != "key"})
        self.assertEqual(self.fleet("stop", "K-1").strip(), "STOP: K-1 ABORTED")
        self.assertEqual(self.herdr()["closed"], ["sp1"])

    def test_stop_of_a_failed_worker_names_the_space_it_leaves(self):
        for case, extra, part, says in (("not listed", [], "herdr-app ls", "the Herdr spaces could not be listed"),
                                        ("another tab", ["t9"], "nothing", "stays open: it holds another terminal")):
            with self.subTest(case):
                put(self.fake / "hc.json", json.dumps({"next": 9, "sent": [], "terms": {}}))
                self.herdr_up(spaces={"sp1": {"name": "tempo: K-1", "terminal": "t1", "extra": extra}})
                self.record(status="FAILED", reason="run ended with no task folder", terminal="t1", space="sp1",
                            name="tempo: K-1")
                with self.failing(part):
                    out = self.fleet("stop", "K-1")
                self.assertIn("STOP: K-1 already FAILED; ", out)
                self.assertIn(says, out)

    def test_a_second_stop_leaves_a_session_you_resumed_by_hand(self):
        sid = str(uuid.uuid4())
        child = subprocess.Popen([PY, "-c", "import time; time.sleep(60)", "claude", "--resume", sid],
                                 start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.record(backend="headless", status="ABORTED", reason="stopped by you; a session may still run",
                    ended=time.time() - 400, session_id=sid)
        # only these two are listed, so no other process can be taken for it
        table = {os.getpid(): {"command": "python"}, child.pid: {"command": f"claude --resume {sid}"}}
        with mock.patch.object(tempo_procs, "snapshot", lambda: table):
            out = self.fleet("stop", "K-1")
        self.assertIn("no session of its run was found", out)
        self.assertIsNone(child.poll())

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

class SessionEdges(Base):
    def done_task(self):
        d = self.task("K-1")
        self.state("set", d, "--pr", "https://github.com/o/r/pull/7")
        self.state("set", d, "--stage", "DONE")
        state_seed.set_written(d, time.time() - 120, events=True)
        return d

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

    def test_a_pause_of_yours_is_told_each_time_the_worker_parks_and_a_campaigns_is_not(self):
        """#375: `pause` returned `pause pending`, the worker parked later and the watcher said nothing."""
        def pause(by):
            return lambda: self.set("A-1", pause={"at": time.time(), "by": by})

        def park():
            self.assertTrue(tempo_fleet.park("A-1", {"RUNNING"}))

        def resume():
            self.set("A-1", status="RUNNING", pause=None, reason=None)

        def heads(lines):
            return [x.split("  ")[:2] for x in lines if not x.startswith("FLEET")]

        for sid in ("", "S1"):  # another session's worker, then one that this session started
            with self.subTest(sid), mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": sid}):
                self.record("A-1", status="RUNNING", started_by=sid or None, created=time.time() + 5)
                steps = [pause("you"), park, lambda: None, resume, pause("campaign:c1"), park, lambda: None, resume,
                         pause("you"), park, lambda: None, lambda: self.set("A-1", status="DONE")]
                self.assertEqual(heads(self.run_watch(steps)), [["A-1", "PAUSED"], ["A-1", "PAUSED"], ["A-1", "DONE"]])
                self.set("A-1", status="RUNNING", pause=None)
                self.assertEqual(heads(self.run_watch([pause("you"), park], once=True)), [["A-1", "PAUSED"]])
                self.assertEqual(self.run_watch([], max_s=0.000001)[0][:6], "FLEET:")  # started again: not twice
                self.assertTrue(self.fleet("status", "--wait", "A-1").startswith("A-1  PAUSED"))

    def test_a_watcher_started_again_shows_the_worker_that_still_waits(self):
        d = self.worker("A-1", "T-001")
        (d / "esc-1.md").write_text("## 1 Question\nWhich?\n\n## 2 Kind\nBEHAVIOUR-CHANGE\nCritical: NO\n\n## 4 Options\n- (a) x\n\n## 5 Recommendation\n(a)\n")
        self.state("wait", d, "esc-1.md")
        self.set("A-1", status="WAITING")
        first = self.run_watch([], once=True)
        self.assertIn("NEEDS SESSION: A-1", first)
        self.assertNotIn("OPEN:", "\n".join(first))
        again = self.run_watch([], max_s=0.000001)
        self.assertRegex(again[0], r"^OPEN: 1 still open: A-1 WAITING T-001 \S+ \S+/esc-1\.md \(session\)$")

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
        self.assertEqual([x.split("  ")[:2] for x in out.splitlines()], [["A-1", "WAITING"], ["NEEDS JORGE: A-1"]])
        out = self.fleet("status", "--watch", "--max", "0.1")  # nothing new: it ends only at --max
        self.assertEqual(out.splitlines(), ["OPEN: 1 still open: A-1 WAITING a question (Jorge)", "FLEET: the watcher ends after 0.1 s; start it again to keep watching"])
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
        for pid, want in (("", None), (4242, 4242)):
            data = json.loads((self.fake / "tmux.json").read_text())
            data["sessions"]["tempo-fleet-PD-8"]["pid"] = pid
            put(self.fake / "tmux.json", json.dumps(data))
            self.assertEqual(tempo_fleet.Tmux().probe(tempo_fleet.load("PD-8"))["pid"], want)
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

    def resume(self, *args):
        """`resume` in this process, with no supervisor: (what it printed, the keys it started one for)."""
        out, started = io.StringIO(), []
        with mock.patch.object(tempo_fleet, "ensure_supervisor", lambda key, rec=None: started.append(key)), contextlib.redirect_stdout(out):
            tempo_fleet.main(["resume", "K-1", *args])
        return out.getvalue(), started

    def test_resume_by_the_owner_lifts_its_pause_and_takes_no_words(self):
        self.session()
        tempo_fleet.update("K-1", status="PAUSED", pause={"at": 1.0, "by": "campaign:c1"})
        self.assertIn("takes no words", self.fleet("resume", "K-1", "--by", "campaign:c1", "--", "hi", code=1))
        self.resume("--by", "campaign:c1")
        self.assertEqual((self.rec_of().get("pause"), self.sent()), (None, ["/tempo:resume T-001"]))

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
        self.state("set", d, "--stage", "CI-WAIT", "--next", "CI-WAIT: watch PR 7")
        self.record(key="K-1", status="RUNNING", task="T-001", task_dir=str(d))
        self.record(key="K-2", status="RUNNING", cwd="", task=None, task_dir=None)
        self.gh(down=True)
        got = {r["key"]: r for r in json.loads(self.fleet("status", "--json"))}
        self.assertEqual(got["K-1"]["task_next"], "CI-WAIT: watch PR 7")
        self.assertIsNone(got["K-2"]["task_next"])
        self.assertIn("task_next", got["K-2"])
        self.assertNotIn("pr_status", got["K-1"])

    def test_a_task_with_several_prs_of_its_own_lists_each(self):
        a, b = "https://github.com/o/r/pull/7", "https://github.com/o/r/pull/8"
        st = {"pr": a, "prs": [{"url": a}, {"url": b}]}
        self.assertEqual(tempo_fleet.prs_all(st), [a, b])

    def test_a_checks_call_that_fails_is_unknown_not_no_ci(self):
        u = "https://github.com/o/r/pull/7"
        for err in ("HTTP 401: Bad credentials (https://api.github.com/graphql)", "HTTP 502: Bad Gateway",
                    "API rate limit exceeded"):
            self.gh(prs={u: {"state": "OPEN", "checks_error": err}})
            self.assertEqual(tempo_fleet.pr_look(u), {"url": u, "state": "OPEN", "ci": "?"}, err)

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
        # #200: one fleet watcher, not a notifier per worker re-armed after each answer; a background command (#351)
        self.assertIn("`<fleet> status --wait` (no KEY), as a background Bash command", cmd)
        self.assertIn("`<fleet> status --watch`", cmd)
        self.assertIn("Monitor tool", cmd)
        self.assertNotIn("arms the worker's notifier again", cmd)
        # #187: the fleet session loads only the rubric, not the whole stage machine, and names its own paths
        self.assertNotIn("Load the TEMPO `orchestrator` skill", cmd)
        self.assertIn("Load the TEMPO `triage-rubric` skill", cmd)
        self.assertIn("/../orchestrator", cmd)
        orch = _skill.orchestrator()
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
                                           # 0.7, 0.22 and 0.23 whole in references/, and 0.7's short line
                                           ("SKILL.md and references/", orch,
                                            r"(?m)^0\.(?:7|22|23) .*?else `python3 [^`]+`", 4)):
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
        self.assertIn("--wait", out.getvalue())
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
                               lambda repo: (dict(tempo_fleet.DEFAULTS), 3, [], None)), \
                mock.patch.dict(os.environ, TEMPO_FLEET_HANDSHAKE="1"):
            return self.run_main("start", "K-2", "--repo", self.repo, "--", "add a thing", after=after)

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

    def test_a_child_in_the_archive_asks_nothing(self):
        child = self.repo / ".tempo" / "archive" / "T-002"
        state_seed.seed_task(child.parent, child.name, {"task": "T-002", "stage": "BUILD", "status": "WAITING-ON-JORGE",
                                                        "waiting": "esc-1.md", "children": {}})
        st = {"status": "RUNNING", "children": {"api": {"folder": str(child)}}}
        self.assertIsNone(tempo_fleet.asked(st))
        self.assertIsNone(tempo_fleet.waiting_line({"task_dir": str(self.repo)}, st))


class StateMachine(Base):
    """Status x command x backend edges of the worker state machine."""

    def term(self, status="idle", screen="", state="live", key="K-1", pid=None):
        put(self.fake / "hc.json", json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": key, "tempo-fleet-run": "run1"}, "state": state,
            "status": status, "turn": 4, "screen": screen, "pid": pid}}}))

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
        state_seed.set_written(d, time.time() - 120, events=True)
        self.record(task="T-001", task_dir=str(d), resumed_from=old, resumed_at=time.time() - 60, **fields)
        return d

    def write_status(self, d, status):
        self.state(*(["drop", d, "--why", "x"] if status == "DROPPED" else ["set", d, "--status", status]))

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

    def test_a_new_end_written_during_a_look_ends_the_session_at_the_next_look(self):
        self.term(status="working")
        d = self.resumed_on("ABORTED", terminal="t1", runs=[{"start": time.time() - 60}])
        with self.written_during_the_look(d, "ABORTED"):
            self.assertIsNotNone(self.look())
        self.assertEqual(self.status_now(), "RUNNING")
        self.assertIsNone(self.look())
        self.assertEqual(self.status_now(), "ABORTED")

    def test_a_resume_that_writes_before_it_sets_running_does_not_end_the_worker(self):
        self.term(status="working")
        d = self.resumed_on("ABORTED", terminal="t1", runs=[{"start": time.time() - 60}])
        for change in (("--autopilot", "on"), ("--base-commit", "def")):
            self.state("set", d, *change)
            self.assertIsNotNone(self.look())
            self.assertEqual(self.status_now(), "RUNNING")
        self.state("set", d, "--status", "ABORTED")  # the new session ends it with the status it had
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
        self.assertTrue(text.startswith("PR https://github.com/o/r2/pull/8 waits on a merge"), text)
        self.assertNotIn("r1/pull/5", text)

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

    def test_the_answer_of_a_question_over_ten_minutes_old_waits_for_a_slot(self):
        d = self.task("K-1")
        (d / "esc-1.md").write_text("# x\n")
        self.state("wait", d, "esc-1.md")
        self.busy(3)
        launched = mock.patch.object(tempo_fleet, "launch")
        with mock.patch.object(tempo_fleet, "sup_alive", lambda r: True), launched as launch:
            rec = self.record(backend="headless", status="WAITING", task="T-001", task_dir=str(d), runs=[{"start": 1, "end": 2}])
            self.assertFalse(tempo_fleet.hold_answer(rec, "take b"))  # it just asked: its place is still its own
            state_seed.seed_task(d.parent, d.name, {**tempo_state.read(d), "waiting_since": "2026-01-01 10:00"})
            with mock.patch.dict(os.environ, {"TEMPO_FLEET_ADMITTED": "1"}):
                self.assertFalse(tempo_fleet.hold_answer(rec, "take b"))  # a campaign has its own queue
            self.assertTrue(tempo_fleet.hold_answer(rec, "take b"))
            tempo_fleet.tick(tempo_fleet.load("K-1"))
            rec = tempo_fleet.load("K-1")
            self.assertEqual((rec["status"], rec["held_answer"]["words"]), ("WAITING", "take b"))
            self.assertIn("waits for a place: slot: 3 of 3", rec["reason"])
            launch.assert_not_called()
            tempo_fleet.update("B-0", status="DONE")
            tempo_fleet.tick(rec)
            rec = tempo_fleet.load("K-1")
            self.assertEqual((rec["status"], rec["pending"], rec.get("held_answer")), ("RELAUNCH", "/tempo:resume T-001 take b", None))

    def waits_at_ci(self, file, next_="CI-WAIT: watch PR 7", **fields):
        """A worker whose task waits at CI-WAIT: `esc-1.md` for a stuck PR, `pr.md` for the merge wait of TEMPO 0.54.0."""
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", next_)
        (d / file).write_text("# x\n")
        self.state("wait", d, file)
        return d, self.record(terminal="t1", task="T-001", task_dir=str(d),
                              runs=[{"start": 1, "session_id": "sid"}], **fields)

    def step(self, idle=True):
        """One supervisor step; idle: the grace the session of a stuck PR gets is over."""
        with mock.patch.object(tempo_fleet, "PARK_GRACE", 0 if idle else 1000):
            return tempo_fleet.tick(tempo_fleet.load("K-1"))

    def open_terms(self):
        return "t1" in self.hc()["terms"]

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

    def test_status_of_an_ended_worker_whose_session_is_open_says_how_to_attach(self):
        self.term()
        self.record(status="ABORTED", terminal="t1", runs=[{"start": 1, "end": 2, "session_id": "sid"}])
        self.assertIn("hc attach t1", self.fleet("status", "K-1"))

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

    def test_a_task_with_a_second_open_pr_keeps_its_session(self):
        self.term()
        d, _ = self.waits_at_ci("esc-1.md")
        self.state("pr", d, "add", "https://github.com/o/r2/pull/8", "--base", "main", "--checkout", self.repo)
        self.step()
        self.step()
        self.assertTrue(self.open_terms())  # it may still watch that PR
        self.state("pr", d, "merged", "https://github.com/o/r2/pull/8")
        self.step()
        self.assertFalse(self.open_terms())

    def test_a_stuck_pr_closes_its_tmux_session_but_not_over_a_dialog(self):
        live = {"alive": True, "status": "idle", "turn": None}
        screens = ["Do you want to proceed?\n\u276f 1. Yes\n  2. No\n", "PR 7: no check moved for 60 min.\n> "]
        self.waits_at_ci("esc-1.md", backend="tmux")
        for screen, ended in zip(screens, (0, 1)):
            with mock.patch.object(tempo_fleet.Tmux, "read", return_value=screen), \
                    mock.patch.object(tempo_fleet.Tmux, "probe", side_effect=[live, live, {"alive": False}]), \
                    mock.patch.object(tempo_fleet.Tmux, "end") as end:
                self.step()
                self.assertEqual(end.call_count, ended, screen)

    def test_a_worker_with_a_question_or_at_its_ci_watch_keeps_its_session(self):
        self.term()
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        self.record(terminal="t1", task="T-001", task_dir=str(d))
        self.step()
        self.step()
        self.assertEqual(tempo_fleet.load("K-1")["status"], "CI-WAIT")
        self.state("set", d, "--stage", "BUILD", "--next", "x")
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.step()
        self.step()
        self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        self.assertTrue(self.open_terms())

    def test_a_merge_wait_of_an_older_version_is_resumed_once_and_bare(self):
        # TEMPO 0.54.0 parked a green PR on its merge: the task gets one resume, which ends it, and no loop of them
        for fields in ({}, {"backend": "headless", "status": "CI-WAIT", "pid": None, "terminal": None}):
            with self.subTest(fields=fields):
                self.setUp()
                self.term()
                d = self.task("K-1")
                self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7",
                           "--next", "CI-WAIT: green, waiting on merge")
                (d / "pr.md").write_text("# PR\n")
                self.state("wait", d, "pr.md")
                self.record(**{"terminal": "t1", "task": "T-001", "task_dir": str(d), "status": "WAITING",
                               "runs": [{"start": 1, "end": 2, "session_id": "sid"}], **fields})
                self.step()
                rec = tempo_fleet.load("K-1")
                self.assertIn("/tempo:resume T-001", [rec.get("pending"), *[x[-1] for x in self.hc()["sent"]]])
                self.assertEqual((rec["unparked"], rec["answer"]), (True, None))
                self.state("wait", d, "--clear")
                self.state("wait", d, "pr.md")  # a session that parks it again
                tempo_fleet.update("K-1", status="WAITING", pending=None)
                self.term()
                self.step()
                self.assertEqual(tempo_fleet.load("K-1")["status"], "WAITING")
                self.assertEqual(self.hc()["sent"], [])

    def test_a_dependent_starts_when_its_dependency_is_done_not_while_its_pr_is_watched(self):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", "CI-WAIT: watch PR 7")
        self.record(task="T-001", task_dir=str(d))
        self.assertEqual(tempo_fleet.dep_state("K-1")[:2], (False, False))
        self.state("set", d, "--stage", "DONE", "--status", "DONE")
        self.assertEqual(tempo_fleet.dep_state("K-1")[:2], (True, False))


class DeadWorker(Base):
    """#345: the Claude process of a worker ends and its terminal stays open."""

    TERM, CLAUDE = 900001, 900002
    term, look, status_now = StateMachine.term, StateMachine.look, StateMachine.status_now

    def table(self, *claudes, term="zsh"):
        """A process listing: this process, the terminal's own one, and (pid, parent) for each Claude."""
        rows = [(os.getpid(), 1, "python"), (self.TERM, 1, term), *((p, up, "claude --session-id sid") for p, up in claudes)]
        return {p: {"pid": p, "ppid": up, "start": f"s{p}", "command": cmd} for p, up, cmd in rows}

    def looks(self, *tables):
        """One look for each process listing; an exception is a listing that fails."""
        out = []
        for t in tables:
            with mock.patch.object(tempo_procs, "snapshot", side_effect=[t]):
                self.look()
            out.append(self.status_now())
        return out

    def worker(self, d=None):
        """A worker the backend calls `working`: (its task folder, a listing with its Claude, one without)."""
        self.term(status="working", pid=self.TERM)
        d = d or self.task("K-1")
        self.record(terminal="t1", task="T-001", task_dir=str(d), runs=[{"start": time.time() - 60}])
        return d, self.table((self.CLAUDE, self.TERM)), self.table()

    def command(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(tempo_fleet, "ensure_supervisor"), \
                mock.patch.object(tempo_procs, "snapshot", return_value=self.table()) as listed:
            tempo_fleet.main(list(args))
        self.assertEqual(listed.call_count, 2)  # its own two looks
        self.assertEqual(self.hc()["sent"], [])
        return tempo_fleet.load("K-1")

    def test_a_killed_worker_is_stalled_at_the_second_look(self):
        for stage in ("BUILD", "CI-WAIT"):
            with self.subTest(stage):
                p = subprocess.Popen(["bash", "-c", "(exec -a claude sleep 99) & echo $!; wait; exec sleep 99"],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                self.addCleanup(p.stdout.close)
                self.addCleanup(p.wait)
                self.addCleanup(p.kill)
                claude = int(p.stdout.readline())
                self.term(status="working" if stage == "BUILD" else "idle", pid=p.pid)
                d = self.task("K-1") if stage == "BUILD" else d
                self.state("set", d, "--stage", stage, "--next", "CI-WAIT: watch PR 7")
                self.record(terminal="t1", task="T-001", task_dir=str(d), runs=[{"start": time.time() - 60}])
                deadline = time.time() + 10
                while not (tempo_fleet.load("K-1").get("claude_seen") or {}).get("pid") and time.time() < deadline:
                    self.look()
                self.assertEqual(tempo_fleet.load("K-1")["claude_seen"]["pid"], claude)
                before = self.status_now()
                os.kill(claude, signal.SIGKILL)
                while tempo_procs.alive(claude) and time.time() < deadline:
                    time.sleep(0.02)
                self.look()
                self.assertEqual(self.status_now(), before)
                self.look()
                rec = tempo_fleet.load("K-1")
                self.assertEqual(rec["status"], "STALLED")
                self.assertRegex(rec["reason"], rf"^its Claude process ended about \d\d:\d\d at {stage} while the terminal")

    def test_words_for_a_dead_worker_start_a_new_session(self):
        _, alive, dead = self.worker()
        self.assertEqual(self.looks(alive, dead, dead), ["RUNNING", "RUNNING", "STALLED"])
        rec = self.command("resume", "K-1", "--", "go on")
        self.assertEqual((rec["status"], rec["pending"]), ("RELAUNCH", "/tempo:resume T-001 go on"))

    def test_words_for_a_dead_worker_are_not_typed_when_the_listing_fails(self):
        _, alive, dead = self.worker()
        self.looks(alive, dead, dead)
        with mock.patch.object(tempo_procs, "snapshot", return_value={}):
            rec = tempo_fleet.wake(tempo_fleet.load("K-1"), "go; touch x")
        self.assertEqual((self.hc()["sent"], rec["status"], rec.get("pending")),
                         ([], "RELAUNCH", "/tempo:resume T-001 go; touch x"))

    def test_an_answer_for_a_dead_worker_is_not_typed_when_the_listing_fails(self):
        d, alive, dead = self.worker()
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        self.assertEqual(self.looks(alive, dead, dead), ["WAITING"] * 3)
        self.assertNotIn("Claude process", tempo_fleet.load("K-1")["reason"])
        with mock.patch.object(tempo_procs, "snapshot", return_value={}):
            rec = tempo_fleet.wake(tempo_fleet.load("K-1"), "a; touch x")
        self.assertEqual((self.hc()["sent"], rec["status"], rec.get("pending")),
                         ([], "RELAUNCH", "/tempo:resume T-001 a; touch x"))

    def test_an_open_question_keeps_a_dead_worker_waiting_and_a_lost_answer_comes_back(self):
        d, alive, dead = self.worker()
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        with mock.patch.object(tempo_fleet, "tell", side_effect=lambda rec, *a, **k: rec) as told:
            self.assertEqual(self.looks(alive, dead, dead), ["WAITING"] * 3)
            self.assertNotIn("Claude process", str(told.call_args_list))
            rec = self.command("answer", "K-1", "--", "take b")
            self.assertEqual((rec["status"], rec["pending"]), ("RELAUNCH", "/tempo:resume T-001 take b"))
            # the same answer, typed into a session that was killed before it used it
            tempo_fleet.update("K-1", status="RUNNING", reason=None)
            told.reset_mock()
            self.assertEqual(self.looks(alive, dead, dead, dead), ["RUNNING", "RUNNING", "WAITING", "WAITING"])
            self.assertEqual(len({c.args[2] for c in told.call_args_list}), 1)  # `tell` sends the same text once
        self.assertIn("its Claude process ended before it used your answer", tempo_fleet.load("K-1")["reason"])
        self.assertEqual(self.command("resume", "K-1")["pending"], "/tempo:resume T-001 take b")

    def test_a_worker_that_is_not_proved_dead_stays_running(self):
        term, claude = self.TERM, self.CLAUDE
        d, alive, dead = self.worker()
        cases = {"the terminal's own process is Claude": [self.table(term="claude --session-id sid")] * 3,
                 "a Claude started again in the terminal": [alive, dead, self.table((7, term)), dead],
                 "never seen": [dead, dead, dead],
                 "its Claude left the terminal": [alive, self.table((claude, 1)), self.table((claude, 1))],
                 "a listing that failed or is partial": [alive, RuntimeError("ps"), {}, {os.getpid(): dead[os.getpid()]}],
                 "seen in another run": [alive, "run2", dead, dead]}
        for name, tables in cases.items():
            with self.subTest(name):
                self.worker(d)
                if "run2" in tables:
                    self.looks(tables[0])
                    data = self.hc()
                    data["terms"]["t1"]["labels"]["tempo-fleet-run"] = "run2"
                    put(self.fake / "hc.json", json.dumps(data))
                    tempo_fleet.update("K-1", run_id="run2")
                    tables = tables[2:]
                self.assertEqual(set(self.looks(*tables)), {"RUNNING"})

    def test_a_failed_listing_keeps_the_first_look_and_a_write_to_the_task_starts_again(self):
        d, alive, dead = self.worker()
        self.assertEqual(self.looks(alive, dead, {}, dead, {}), ["RUNNING"] * 3 + ["STALLED"] * 2)
        self.worker(d)
        self.looks(alive, dead)
        time.sleep(0.01)
        self.state("set", d, "--next", "a session resumed elsewhere writes this")
        self.assertEqual(self.looks(dead, dead), ["RUNNING", "STALLED"])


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

    def test_a_worker_at_a_limit_does_not_wait_for_its_own_open_session(self):
        self.cap_machine(1)
        self.hand("T-X", fleet="B-1", args=worker_args("B-1"))
        with no_environment():
            self.assertIsNone(tempo_fleet.slot_wait(self.theirs(status="LIMIT")))

    def test_a_hand_session_over_ten_minutes_at_a_question_holds_no_place(self):
        for since, held in ((time.time() - 60, ["T-X"]), (time.time() - 700, [])):
            with self.subTest(held):
                p = self.hand("T-X")
                state_seed.seed_task(p.folder.parent, p.folder.name, {
                    "task": "T-X", "status": "WAITING-ON-JORGE", "stage": "SPEC", "waiting": "esc-1.md",
                    "waiting_since": time.strftime("%Y-%m-%d %H:%M", time.localtime(since))})
                self.assertEqual(tempo_procs.hand_sessions(), held)
                p.end()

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

class MachineHold(Base):
    """A fleet holds new workers while the machine is saturated, as a campaign does (#392)."""

    HOLD = {"min_free_pct": 10, "swap_growth_mb": 512, "max_swap_pct": 60, "critical_swap_pct": 100, "max_load": 1.5,
            "hold_max_minutes": 30}

    def setUp(self):
        super().setUp()
        # for the tests that call queue_step themselves: their other workers have no supervisor process
        self.alive = mock.patch.object(tempo_fleet, "sup_alive", lambda r: True)

    def step(self, rec):
        """One queue_step with the launch faked: (whether it launched, the record after)."""
        with self.alive, mock.patch.object(tempo_fleet, "launch") as launched:
            tempo_fleet.queue_step(rec)
        return launched.called, tempo_fleet.load(rec["key"])

    def queued(self, key="K-1", **fields):
        return self.record(key=key, status="QUEUED", backend="headless", **{"machine": dict(self.HOLD), **fields})

    def queued_lines(self, key="K-1"):
        return [x.split("queued: ", 1)[1] for x in tempo_fleet.log_path(key).read_text().splitlines() if "queued: " in x]

    def test_a_new_worker_queues_on_a_loaded_machine_and_starts_once_it_is_calm(self):
        self.signals(load_per_cpu=2.3)
        out = self.fleet("start", "K-1", "--repo", self.repo, "--", "add x")
        self.assertIn("K-1  QUEUED", out)
        self.assertIn("machine: load: 2.3 per CPU (max 1.5)", out)
        self.assertEqual(tempo_fleet.load("K-1")["machine"], self.HOLD)
        self.signals(load_per_cpu=0.2)
        self.until("K-1", {"RUNNING"})

    def test_the_repo_s_campaign_keys_are_the_fleet_s(self):
        self.config("campaign:\n  max_load: 3\n  min_free_pct: 20\n  hold_max_minutes: 5\n")
        self.signals(load_per_cpu=2.3, free_pct=15)
        self.assertIn("machine: memory: 15% free (min 20)", self.fleet("start", "K-1", "--repo", self.repo, "--", "x"))
        self.assertEqual(tempo_fleet.load("K-1")["machine"],
                         {**self.HOLD, "max_load": 3, "min_free_pct": 20, "hold_max_minutes": 5})
        self.signals(load_per_cpu=2.3, free_pct=50)
        self.until("K-1", {"RUNNING"})

    def test_a_campaign_s_worker_is_not_held_again_and_the_mark_stays_out_of_its_session(self):
        self.signals(load_per_cpu=9)
        self.env["TEMPO_FLEET_ADMITTED"] = "1"
        # main() in this process leaves the mark in the module: restored for the tests that come after
        with mock.patch.dict(os.environ, {"TEMPO_FLEET_ADMITTED": "1"}), \
                mock.patch.object(tempo_fleet, "ADMITTED", False):
            self.fleet("start", "K-1", "--repo", self.repo, "--backend", "headless", "--", "add x")
        self.until("K-1", {"DONE"})
        self.assertIsNone(tempo_fleet.load("K-1")["machine"])
        (call,) = self.calls()
        self.assertIsNone(call["env"]["TEMPO_FLEET_ADMITTED"])

    def test_only_a_new_worker_is_held(self):
        self.signals(load_per_cpu=9)
        launched, _ = self.step(self.queued(runs=[{"start": 1, "end": 2}], pending="/tempo:resume T-001 ci-verdict: RED"))
        self.assertTrue(launched)

    def test_a_record_of_an_older_version_holds_nothing(self):
        self.signals(load_per_cpu=9, free_pct=1)
        launched, _ = self.step(self.record(status="QUEUED", backend="headless"))
        self.assertTrue(launched)

    def test_a_reason_whose_numbers_change_is_logged_once(self):
        self.signals(load_per_cpu=2.3)
        launched, rec = self.step(self.queued())
        sig = tempo_fleet.watch_sig(rec, None, rec["status"])
        self.signals(load_per_cpu=4.1)
        _, rec = self.step(rec)
        self.assertFalse(launched)
        self.assertEqual(rec["reason"], "machine: load: 4.1 per CPU (max 1.5)")
        self.assertEqual(self.queued_lines(), ["machine: load: 2.3 per CPU (max 1.5)"])
        self.assertEqual(tempo_fleet.watch_sig(rec, None, rec["status"]), sig)
        self.signals(free_pct=4)
        self.step(rec)
        self.assertEqual(self.queued_lines()[1:], ["machine: memory: 4% free (min 10)"])

    def test_a_full_slot_is_named_before_the_machine(self):
        self.signals(load_per_cpu=9)
        self.record(key="B-0", status="RUNNING")
        launched, rec = self.step(self.queued(cap=1))
        self.assertFalse(launched)
        self.assertIn("slot: 1 of 1", rec["reason"])

    def test_swap_that_grew_between_polls_holds(self):
        self.signals(swap_mb=100)
        rec = self.queued(cap=1)
        self.record(key="B-0", status="RUNNING")
        _, rec = self.step(rec)  # no place yet: the sample is kept all the same
        self.assertEqual([x[1] for x in rec["swap"]], [100])
        tempo_fleet.update("B-0", status="DONE")
        self.signals(swap_mb=900)
        later = time.time() + 400
        with mock.patch.object(tempo_fleet, "now", lambda: later):
            launched, rec = self.step(rec)
        self.assertFalse(launched)
        self.assertEqual(rec["reason"], "machine: swap: grew 800 MB in 6 min (max 512)")

    def held(self, ago, seen=0, **fields):
        """A new worker the machine has held for `ago` seconds, last looked at `seen` seconds ago."""
        t = time.time()
        return self.queued(held={"since": t - ago, "seen": t - seen}, **fields)

    def test_held_too_long_with_no_other_worker_running_one_starts_anyway(self):
        self.signals(load_per_cpu=9)
        self.assertFalse(self.step(self.held(29 * 60))[0])
        self.record(key="P-1", status="PAUSED")  # parked: it runs nothing
        launched, rec = self.step(self.held(31 * 60))
        self.assertTrue(launched)
        self.assertNotIn("held", rec)
        self.assertIn("held too long: started anyway", tempo_fleet.log_path("K-1").read_text())

    def test_held_too_long_with_no_free_slot_it_is_not_said_to_start(self):
        self.signals(load_per_cpu=9)
        self.record(key="P-1", status="PAUSED")  # runs nothing, and keeps its slot
        launched, rec = self.step(self.held(31 * 60, cap=1))
        self.assertFalse(launched)
        self.assertIn("slot: 1 of 1", rec["reason"])
        self.assertIsNone(rec.get("held"))
        self.assertNotIn("started anyway", tempo_fleet.log_path("K-1").read_text())

    def test_the_clock_of_a_held_worker_runs_only_while_no_other_worker_has_a_session(self):
        self.signals(load_per_cpu=9)
        self.record(key="B-0", status="RUNNING")
        launched, rec = self.step(self.held(31 * 60))
        self.assertFalse(launched)
        self.assertIsNone(rec.get("held"))
        tempo_fleet.update("B-0", status="DONE")
        launched, rec = self.step(rec)
        self.assertFalse(launched)  # it starts now
        self.assertLess(time.time() - rec["held"]["since"], 60)

    def test_hold_max_minutes_0_never_starts_one(self):
        self.signals(load_per_cpu=9)
        self.assertFalse(self.step(self.held(10 ** 6, machine={**self.HOLD, "hold_max_minutes": 0}))[0])

    def test_an_unconfirmed_launch_counts_and_the_line_names_it(self):
        self.signals(load_per_cpu=9)
        self.record(key="S-1", status="STALLED", launching={"step": "run"})
        launched, rec = self.step(self.held(31 * 60))
        self.assertFalse(launched)
        self.assertEqual(rec["reason"], "machine: load: 9 per CPU (max 1.5); not started anyway while S-1 may still "
                                        "run: resume or stop it")

    def test_an_orphaned_record_counts_and_the_line_names_it(self):
        self.signals(load_per_cpu=9)
        self.record(key="R-1", status="RELAUNCH", supervisor_pid=4242, repo_id="another")
        self.record(key="S-1", status="STALLED", launching={"step": "run"})
        with mock.patch.object(tempo_fleet, "sup_alive", lambda r: r["key"] == "S-1"):
            tempo_fleet.queue_step(self.held(31 * 60))
        self.assertEqual(tempo_fleet.load("K-1")["reason"],
                         "machine: load: 9 per CPU (max 1.5); not started anyway while R-1 may still run: run repair, "
                         "or stop it; S-1 may still run: resume or stop it")

    def test_a_worker_that_ends_by_itself_is_waited_for_without_a_note(self):
        self.signals(load_per_cpu=9)
        self.record(key="S-1", status="STALLED", launching={"step": "run"})
        self.record(key="B-0", status="RUNNING")
        _, rec = self.step(self.held(31 * 60))
        self.assertEqual(rec["reason"], "machine: load: 9 per CPU (max 1.5)")

    def test_at_critical_swap_none_is_started_anyway(self):
        self.signals(swap_mb=1000, ram_mb=1000)
        launched, rec = self.step(self.held(31 * 60))
        self.assertFalse(launched)
        self.assertEqual(rec["reason"], "machine: swap: 1000 MB used, 100% of memory (max 60); not started anyway at "
                                        "critical swap (100% of memory)")
        self.signals(swap_mb=900, ram_mb=1000)  # under critical, still held: the clock ran on
        self.assertTrue(self.step(rec)[0])

    def test_critical_swap_pct_0_starts_one_anyway(self):
        self.signals(swap_mb=2000, ram_mb=1000)
        self.assertTrue(self.step(self.held(31 * 60, machine={**self.HOLD, "critical_swap_pct": 0}))[0])

    def test_a_pause_restarts_the_clock(self):
        self.signals(load_per_cpu=9)
        self.held(31 * 60, pause={"at": 1, "by": "you"})
        self.assertTrue(tempo_fleet.park("K-1", {"QUEUED"}))
        self.assertNotIn("held", tempo_fleet.load("K-1"))

    def test_time_nobody_looked_is_no_hold(self):
        self.signals(load_per_cpu=9)
        launched, rec = self.step(self.held(3600, seen=1800))  # the machine slept, or the supervisor was down
        self.assertFalse(launched)
        self.assertLess(time.time() - rec["held"]["since"], 60)


if __name__ == "__main__":
    unittest.main()
