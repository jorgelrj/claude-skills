"""Tests for tempo_campaign.py (a planned batch of TEMPO tasks run to the end on the fleet) against a fake
tempo_fleet.py. Nothing here starts a worker, a session or a real fleet supervisor.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders, with TEMPO_CACHE pointed at one.

The fake fleet (TEMPO_CAMPAIGN_FLEET) keeps its records in the JSON file $FAKE_FLEET_STATE: `records` (key ->
record, in fleet's shapes), `refuse` (key -> the reason start refuses it), `resume_fails`, `pause_fails`,
`required_checks` (given to new records) and `now` (the `created` of new records, so a test's clock and the fake's
agree). Each call's argv goes to $FAKE_FLEET_STATE.calls. Machine signals come from the file $TEMPO_CAMPAIGN_MACHINE.
"""
import contextlib
import io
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
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_campaign as tc  # noqa: E402
REAL_SPAWN = tc.spawn_supervisor  # Base replaces it; the supervisor tests use the real one
REAL_RESOLVE = tc.resolve_config  # Base replaces it too
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_usage  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import register  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

PY = sys.executable

FAKE_FLEET = r'''#!PY
import json, os, sys, time
sys.path.insert(0, @SCRIPTS@)
import tempo_os
f = os.environ["FAKE_FLEET_STATE"]
a = sys.argv[1:]
lk = open(f + ".lock", "a+")
if a[0] != "status":
    tempo_os.lock(lk)  # held to the exit: a change never loses another one (or a test's)
s = json.load(open(f)) if os.path.exists(f) else {}
s.setdefault("records", {})
with open(f + ".calls", "a") as c:  # apart from the records: a status read never writes over a test's change
    c.write(json.dumps(a) + "\n")
ENDED = ("DONE", "FAILED", "ABORTED")
def save():  # whole or not at all: a test reading the file while this writes never sees it half written
    tmp = "%s.tmp%d" % (f, os.getpid())
    with open(tmp, "w") as o:
        json.dump(s, o, indent=1)
    tempo_os.replace(tmp, f)
def out(r):  # fleet's line: key, shown status, task, stage, ...
    d = dict(r)
    d["line"] = "%s  %s  %s  %s" % (r["key"], r.get("shown") or r["status"], r.get("task") or "-",
                                    (r.get("task_state") or {}).get("stage") or "-")
    return d
def stored(r):  # `status --json` lists the stored records: no task_state, PRs or waiting line (read per KEY)
    if r.get("status") == "UNREADABLE":
        return dict(r)
    return {k: v for k, v in out(r).items() if k not in ("task_state", "pr_status", "waiting_line")}
if a[0] == "status":
    if a[1:] == ["--json"]:
        print(json.dumps([stored(r) for r in s["records"].values()])); sys.exit(0)
    r = s["records"].get(a[1])
    if r is None:
        sys.stderr.write("tempo_fleet: no worker %s\n" % a[1]); sys.exit(1)
    if r.get("status") == "UNREADABLE":
        sys.stderr.write("tempo_fleet: %s cannot be read\\n" % a[1]); sys.exit(1)
    d = out(r)
    for k, v in (("pr_status", []), ("task_state", None), ("waiting_line", None)):
        d.setdefault(k, v)
    print(json.dumps(d)); sys.exit(0)
key = a[1]
r = s["records"].get(key)
if a[0] == "start":
    if key in s.get("refuse", {}):
        sys.stderr.write("tempo_fleet: %s\n" % s["refuse"][key]); sys.exit(1)
    if r and r["status"] not in ENDED:
        sys.stderr.write("tempo_fleet: %s is already in the fleet (%s)\n" % (key, r["status"])); sys.exit(1)
    s["records"][key] = {"key": key, "status": "RUNNING", "created": s.get("now") or time.time(), "moves": 0,
                         "runs": [], "required_checks": s.get("required_checks", []), "reason": None, "task": key,
                         "task_dir": None}
    save(); print("%s  RUNNING" % key); print("NOTIFY: the fleet watcher runs"); sys.exit(0)
if r is None:
    sys.stderr.write("tempo_fleet: no worker %s\n" % key); sys.exit(1)
if a[0] == "pause":
    if s.get("pause_fails") or r["status"] in ENDED:
        sys.stderr.write("tempo_fleet: %s cannot be paused\n" % key); sys.exit(1)
    by = a[a.index("--by") + 1] if "--by" in a else "you"
    if not r.get("pause"):
        r["pause"] = {"at": s.get("now") or time.time(), "by": by}
    elif by == "you":
        r["pause"]["by"] = by
    save(); print("%s  %s" % (key, r["status"])); sys.exit(0)
if a[0] == "resume" and s.get("resume_fails"):
    sys.stderr.write("tempo_fleet: %s cannot be resumed\n" % key); sys.exit(1)
if a[0] == "resume" and "--by" in a:  # only its own pause, or a stall with none
    mine = (r.get("pause") or {}).get("by") == a[a.index("--by") + 1]
    if r["status"] in ENDED or (r.get("pause") and not mine) or (not r.get("pause") and r["status"] != "STALLED"):
        print("RESUME: %s not yours; nothing sent" % key); sys.exit(0)
if a[0] == "resume" and r.get("pause") and r["status"] not in ("PAUSED", "STALLED"):  # not parked: withdrawn
    r.pop("pause"); save(); print("%s  %s" % (key, r["status"])); sys.exit(0)
was, r["status"] = r["status"], "ABORTED" if a[0] == "stop" else "RUNNING"
if a[0] in ("resume", "stop"):
    r.pop("pause", None)
r["moves"] = r.get("moves", 0) + (was != r["status"])  # as fleet's _save: status changes only
r["writes"] = r.get("writes", 0) + 1
save()
print("STOP: %s ABORTED" % key if a[0] == "stop" else "%s  RUNNING" % key)
if a[0] in ("answer", "resume"):
    if len(a) > 2 and "--by" not in a:  # words were given: fleet's SENT line, then (unless switched off) its NOTIFY line
        # as fleet's sent_line: the typed text is `/tempo:resume <task> <words>`
        print("SENT: %s %d chars to tmux:t" % (key, len("/tempo:resume %s %s" % (r.get("task") or key, a[-1]))))
    if os.environ.get("TEMPO_FLEET_NOTIFY_LINE") != "0":
        print("NOTIFY: the fleet watcher runs")
sys.exit(0)
'''


def hand_session(case, sessions, tid, exe="claude", status="RUNNING", stage="BUILD", parent=None, fleet=None,
                 folder=None, env=None, args=()):
    """A hand-started TEMPO session: a live stub process named `exe` that lists one task folder in `sessions`."""
    stub = case.tmp / "hand" / tid / exe
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text("import time\ntime.sleep(600)\n")
    p = subprocess.Popen([PY, str(stub), *args], env={**os.environ, **(env or {})})

    def end():
        p.kill()
        p.wait()
    case.addCleanup(end)
    d = folder or case.tmp / "hand" / tid / ".tempo" / tid
    d.mkdir(parents=True, exist_ok=True)
    st = {"task": tid, "status": status, "stage": stage, "parent": parent}
    if fleet:
        st["fleet"] = fleet
    state_seed.seed_task(d.parent, d.name, st)
    state_seed.seed_session(p.pid, [d], cache=sessions.parent)
    p.folder, p.end = d, end
    return p


def worker_args(key):
    """The adjacent pair tempo_fleet.worker_argv writes on a worker's command line."""
    return ("--session-id", "0c0ffee0-1111-2222-3333-444455556666", "--name", f"tempo-fleet {key}")


@contextlib.contextmanager
def no_environment():
    """The process table as native Windows gives it: no environment."""
    real = tempo_procs.snapshot
    with mock.patch.object(tempo_procs, "snapshot",
                           lambda *a, **k: {pid: {**row, "env": ""} for pid, row in real(*a, **k).items()}):
        yield


def node(nid, **kw):
    n = {"id": nid, "key": nid, "ticket": nid, "title": f"Title {nid}", "flow": "feature", "lane": "M",
         "heavy": False, "heavy_why": "", "weight": None, "estimate_hours": None, "priority": 0,
         "request": f"{nid} do the thing", "decided": [], "questions": []}
    n.update(kw)
    return n


def edge(a, b, kind="after-pr", source="explicit", reason=None):
    return {"from": a, "to": b, "kind": kind, "source": source, "reason": reason or f"Jira: {b} is blocked by {a}"}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cls_tmp = Path(tempfile.mkdtemp(prefix="tempo-campaign-cls-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._cls_tmp, True)
        cls._git_tpl = cls._cls_tmp / "repo-tpl"
        cls._git_tpl.mkdir()
        subprocess.run(["git", "init", "-q", str(cls._git_tpl)], check=True)
        cls._fake_py = cls._cls_tmp / "fake_fleet.py"
        cls._fake_py.write_text(FAKE_FLEET.replace("#!PY", "#!" + PY, 1).replace("@SCRIPTS@", repr(str(SCRIPTS)), 1))

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-campaign-test-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        shutil.copytree(self._git_tpl, self.repo)
        self.fake_py = self._fake_py
        self.state_file = self.tmp / "fleet-state.json"
        self.machine_file = self.tmp / "machine.json"
        self.set_machine()
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_CAMPAIGN_FLEET": str(self.fake_py),
                    "FAKE_FLEET_STATE": str(self.state_file), "TEMPO_CAMPAIGN_MACHINE": str(self.machine_file),
                    "TEMPO_CAMPAIGN_POLL": "0.2", "TEMPO_OWNER": "0", "TEMPO_CLAIM": "0",
                    "TEMPO_MACHINE_FILE": str(self.tmp / "no-machine.json"),
                    "CLAUDE_CONFIG_DIR": str(self.tmp / "claude-home")}  # no real usage reading leaks in
        self.env.pop("TEMPO_FLEET", None)
        self.clock = time.time()
        self.slept = 0.0  # time the fake machine spent asleep: the wall clock runs ahead of the monotonic one
        for p in (mock.patch.dict(os.environ, self.env, clear=True),
                  mock.patch.object(tempo_procs, "HOME_CACHE", self.tmp / "cache"),
                  mock.patch.object(tc, "now", lambda: self.clock),
                  mock.patch.object(tc, "monotonic", lambda: self.clock - self.slept),
                  mock.patch.object(tc, "resolve_config", lambda repo: (tc.merge_settings(self.settings), self.cap)),
                  mock.patch.object(tc, "spawn_supervisor", lambda cid: 4242)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.kill_supervisors)  # first, while the registry is still the test's
        self.settings = {}
        self.cap = 3

    def kill_supervisors(self):
        for r in tc.records():
            pid = r.get("supervisor_pid")
            if pid and pid != 4242 and tc.sup_alive(r):
                try:
                    os.killpg(int(pid), 9)
                except (OSError, ValueError):
                    pass

    # ---- a worker that waits
    def ask(self, key):
        """The worker of `key` stops at a question."""
        self.wait_as(key, "question")

    def wait_as(self, key, wait):
        d = self.repo / ".tempo" / key
        if wait in ("ci-wait", "no-line"):
            self.fleet_set(key, status="CI-WAIT" if wait == "ci-wait" else "WAITING")
            return
        name, stage = {"question": ("esc-1.md", "BUILD"), "gate-pr": ("pr.md", "GATE-PR"),
                       "merge": ("pr.md", "CI-WAIT"), "review": ("pr.md", "CI-WAIT")}[wait]
        ts = {"status": "WAITING-ON-JORGE", "stage": stage, "waiting": name}
        if wait in ("merge", "review"):
            ts["next"] = ("CI-WAIT: changes requested on o/r#1" if wait == "review"
                          else "CI-WAIT: green, waiting on merge")
        self.fleet_set(key, status="WAITING", task_dir=str(d), task_state=ts,
                       waiting_line=f"TEMPO WAITING: {key} {stage} {d / name}")

    @contextlib.contextmanager
    def inside(self, match, run, after=False):
        """Run `run` once inside the first fleet call whose arguments start with `match` (before the call takes
        effect, or after it)."""
        real, seen = tc.fleet, []

        def fleet(*args, **kw):
            if seen or args[:len(match)] != match:
                return real(*args, **kw)
            seen.append(1)
            if after:
                r = real(*args, **kw)
                run()
                return r
            run()
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", fleet):
            yield
        self.assertTrue(seen, match)

    @contextlib.contextmanager
    def before_write(self, name, run):
        """Run `run` once just before the first record write made by a function called `name`."""
        real, seen = tc.update, []

        def update(cid, fn):
            if not seen and fn.__name__ == name:
                seen.append(1)
                run()
            return real(cid, fn)
        with mock.patch.object(tc, "update", update):
            yield
        self.assertTrue(seen, name)

    # ---- the fake fleet
    def fleet_state(self):
        return json.loads(self.state_file.read_text()) if self.state_file.exists() else {"records": {}}

    def save_fleet(self, s):
        tmp = self.state_file.with_name(self.state_file.name + ".tmp-test")
        tmp.write_text(json.dumps(s))
        tempo_os.replace(tmp, self.state_file)

    @contextlib.contextmanager
    def fleet_locked(self):
        """The fake's records, changed under its lock: a supervisor's fake call never overwrites the change."""
        with open(str(self.state_file) + ".lock", "a+") as lk:
            tempo_os.lock(lk)
            s = self.fleet_state()
            yield s
            self.save_fleet(s)

    def fleet_set(self, key, **fields):
        with self.fleet_locked() as s:
            r = s["records"].setdefault(key, {"key": key, "status": "RUNNING", "created": self.clock, "moves": 0,
                                              "runs": [], "required_checks": [], "task": key})
            if "status" in fields and fields["status"] != r.get("status"):
                r["moves"] = r.get("moves", 0) + 1
            r.update(fields)

    def fleet_drop(self, key):
        with self.fleet_locked() as s:
            s["records"].pop(key, None)

    def fleet_conf(self, **fields):
        with self.fleet_locked() as s:
            s.update(fields)

    def calls(self, verb=None):
        p = Path(str(self.state_file) + ".calls")
        got = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
        return [c for c in got if verb is None or c[0] == verb]

    def started(self):
        return [c[1] for c in self.calls("start")]

    def set_machine(self, **fields):
        m = {"free_pct": 50, "swap_mb": 0, "load_per_cpu": 0.5, "emulators": 0}
        m.update(fields)
        self.machine_file.write_text(json.dumps(m))

    def at(self, t):
        self.clock = t
        self.fleet_conf(now=t)

    def pass_time(self, seconds):
        """In place of tc.sleep: the test's clock moves on."""
        self.clock += max(1.0, seconds)

    # ---- plans and campaigns
    def plan(self, nodes, edges=(), cid="camp-1", **kw):
        p = {"version": 1, "id": cid, "title": "Camp", "repo": str(self.repo),
             "source": {"kind": "pasted", "ref": None}, "backend": None, "nodes": list(nodes), "edges": list(edges)}
        p.update(kw)
        return p

    def write_plan(self, plan, name="plan.json"):
        d = self.repo / ".tempo" / "campaigns" / plan["id"]
        d.mkdir(parents=True, exist_ok=True)
        f = d / name
        f.write_text(json.dumps(plan, indent=1))
        return f

    def campaign(self, plan, **settings):
        """A campaign in the registry, as start leaves it, with no supervisor process."""
        self.settings = settings
        f = self.write_plan(plan)
        s = tc.merge_settings(settings)
        rec = tc.new_record(plan, f, self.repo, s, self.cap, tc.analyze(plan, s))
        rec["supervisor_pid"] = None
        tc._save(rec)
        return plan["id"]

    def rec(self, cid="camp-1"):
        return tc.load(cid)

    def st(self, nid, cid="camp-1"):
        return self.rec(cid)["nodes"][nid]["status"]

    def tick(self, cid="camp-1"):
        return tc.tick(cid)

    def run_main(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = tc.main([str(x) for x in args])
        self.assertEqual(got, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def check(self, plan):
        lines = []
        got = tc.run_check(self.write_plan(plan), live_keys=set(), out=lines.append)
        return got, lines


class Check(Base):
    def test_a_good_plan_gives_waves_the_critical_path_and_plan_md(self):
        plan = self.plan([node("A", lane="L"), node("B"), node("C", lane="S"), node("D", lane="S")],
                         [edge("A", "B"), edge("B", "C", "stack"),
                          edge("D", "C", "after-merge", "description", "C's description: needs D deployed")])
        got, lines = self.check(plan)
        self.assertTrue(got)
        self.assertIn("WARN: inferred edge D > C (after-merge): C's description: needs D deployed", lines)
        ok = [x for x in lines if x.startswith("CHECK:")][0]
        self.assertEqual(ok, "CHECK: OK 4 nodes, 3 edges, 3 waves, critical path A > B > C (~6.8 h)")
        md = (self.repo / ".tempo" / "campaigns" / "camp-1" / "plan.md")
        self.assertEqual(lines[-1], f"PLAN: {md}")
        text = md.read_text()
        for want in ("## Wave 0", "## Wave 2", "after D (after-merge) (inferred)", "critical path"):
            self.assertIn(want, text)
        self.assertEqual(got[1]["waves"], {"A": 0, "B": 1, "C": 2, "D": 0})

    def test_warns_for_an_item_already_in_qa_or_done(self):
        for state in ({"status": "QA", "category": "in-progress", "open_subtasks": 0},
                      {"status": "in qa", "category": "in-progress", "open_subtasks": 0},
                      {"status": "Closed", "category": "done", "open_subtasks": 0}):
            got, lines = self.check(self.plan([node("A", tracker_state=state)]))
            self.assertTrue(got)
            self.assertIn(f"WARN: A (A) is already {state['status']} with all its sub-tasks Done; "
                          f"it may have nothing left to build", lines)
            self.assertTrue([x for x in lines if x.startswith("CHECK: OK")])
        r = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "check",
                            str(self.write_plan(self.plan([node("A", tracker_state=state)])))],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0)

    def test_no_done_warning_when_open_subtasks_or_status_say_otherwise(self):
        for state in (None, {"status": "QA", "category": "in-progress", "open_subtasks": 2},
                      {"status": "QA", "category": "in-progress", "open_subtasks": None},
                      {"status": "In Progress", "category": "in-progress", "open_subtasks": 0},
                      {"status": "To Do", "category": "todo", "open_subtasks": 0},
                      {"status": "Done", "category": "done"}):
            n = node("A") if state is None else node("A", tracker_state=state)
            got, lines = self.check(self.plan([n]))
            self.assertTrue(got, lines)
            self.assertFalse([x for x in lines if "is already" in x], (state, lines))

    def test_tracker_state_is_validated(self):
        good = {"status": "QA", "category": "done", "open_subtasks": 0}
        for field, bad in (("open_subtasks", "none"), ("open_subtasks", -1), ("open_subtasks", True),
                           ("open_subtasks", 1.5), ("category", "finished"), ("status", 3)):
            got, lines = self.check(self.plan([node("A", tracker_state={**good, field: bad})]))
            self.assertIsNone(got, (field, bad))
            self.assertTrue([x for x in lines if x.startswith(f"ERROR: A: tracker_state.{field}")], lines)
            self.assertEqual(lines[-1], "CHECK: FAILED 1 errors")
        got, lines = self.check(self.plan([node("A", tracker_state="QA")]))
        self.assertIsNone(got)
        self.assertTrue([x for x in lines if x.startswith("ERROR: A: tracker_state must be an object")], lines)
        got, _ = self.check(self.plan([node("A", tracker_state={**good, "category": "?", "open_subtasks": None})]))
        self.assertTrue(got)

    def test_type_and_enum_errors(self):
        plan = self.plan([node("A", lane="XL", flow="chore", weight=0, request="A --explain it"),
                          node("B", key="has space", priority="high", questions=[{"nope": 1}])],
                         [{**edge("A", "Z", kind="soon", source="guess"), "reason": ""}], id="Bad_ID", backend="cloud")
        got, lines = self.check(plan)
        self.assertIsNone(got)
        text = "\n".join(lines)
        for want in ("id 'Bad_ID'", "A: lane must be S, M or L", "A: flow must be one of", "A: weight must be",
                     "A: request carries --explain", "B: key 'has space'", "B: priority must be an integer",
                     "B: questions must be", "edge A > Z: unknown node Z", "kind must be one of",
                     "source must be explicit or description", "reason must be a non-empty string", "backend"):
            self.assertIn(want, text)
        self.assertTrue(lines[-1].startswith("CHECK: FAILED "))
        self.assertFalse((self.repo / ".tempo" / "campaigns" / "Bad_ID" / "plan.md").exists())

    def test_a_cycle_is_named(self):
        _, lines = self.check(self.plan([node("A"), node("B"), node("C")],
                                        [edge("A", "B"), edge("B", "C"), edge("C", "A")]))
        self.assertIn("ERROR: cycle: A > B > C > A", lines)

    def test_self_edges_duplicates_and_stack_rules(self):
        _, lines = self.check(self.plan(
            [node("A"), node("B"), node("C"), node("P", flow="plan"), node("A2", key="A")],
            [edge("A", "A"), edge("A", "B"), edge("A", "B"), edge("A", "C", "stack"), edge("B", "C", "stack"),
             edge("P", "B", "stack")]))
        text = "\n".join(lines)
        self.assertIn("edge A > A: a node cannot wait on itself", text)
        self.assertIn("edge A > B: duplicate edge", text)
        self.assertIn("C has 2 stack edges (A, B); at most one", text)
        self.assertIn("edge P > B: a stack edge cannot start at a plan node", text)
        self.assertIn("duplicate node key A", text)

    def test_an_edge_end_or_node_id_that_is_no_string_is_an_error_not_a_crash(self):
        p = self.plan([node("A"), node("B")], [{"from": ["A"], "to": "B", "kind": "after-pr", "source": "explicit",
                                                "reason": "x"}, {"from": "A", "to": {"id": "B"}, "kind": "after-pr",
                                                                 "source": "explicit", "reason": "x"}])
        got, lines = self.check(p)
        self.assertIsNone(got)
        self.assertIn("ERROR: edge ['A'] > B: from and to must be node ids (strings)", lines)
        self.assertEqual(lines[-1], "CHECK: FAILED 2 errors")
        got, lines = self.check(self.plan([node("A"), node(["X"])]))
        self.assertIsNone(got)
        self.assertTrue(lines[-1].startswith("CHECK: FAILED"))
        self.run_main("check", self.write_plan(p), code=1)

    def test_the_repo_must_be_a_checkout_or_a_workspace_root(self):
        _, lines = self.check(self.plan([node("A")], repo=str(self.tmp / "nowhere")))
        self.assertTrue(any("is neither a git checkout nor a TEMPO workspace root" in x for x in lines))
        ws = self.tmp / "ws"
        (ws / ".tempo").mkdir(parents=True)
        (ws / ".tempo" / "workspace.yaml").write_text("version: 1\n")
        got, _ = self.check(self.plan([node("A")], repo=str(ws)))
        self.assertTrue(got)

    def test_warnings_for_questions_weight_and_live_keys(self):
        self.settings = {"max_weight": 3}
        plan = self.plan([node("A", lane="L", heavy=True, questions=[{"q": "x?", "recommendation": "y"},
                                                                     {"q": "z?", "recommendation": ""}]),
                          node("B")])
        lines = []
        tc.run_check(self.write_plan(plan), live_keys={"B"}, out=lines.append)
        self.assertIn("WARN: A has 2 open questions", lines)
        self.assertIn("WARN: A weighs 4, over max_weight 3: it will run alone", lines)
        self.assertIn("WARN: B is live in the fleet registry; start will refuse it until it ends", lines)
        self.assertIn("## Open questions", (self.repo / ".tempo" / "campaigns" / "camp-1" / "plan.md").read_text())

    def test_usage_that_cannot_be_read_is_not_no_reading(self):
        with mock.patch.object(tc.tempo_usage, "readings", side_effect=tc.tempo_state.StoreError("busy")):
            got = tc.usage_now({}, time.time())
        self.assertEqual((got["state"], got["five_hour"], got["seven_day"]), ("unreadable", None, None))
        with mock.patch.object(tc.tempo_state, "records", side_effect=tc.tempo_state.StoreError("busy")):
            self.assertEqual(tc.ledger_hours(), {})

    def test_estimates_come_from_the_fleet_ledger_with_three_done_rows(self):
        rows = [("M", "DONE", 30), ("M", "DONE", 60), ("M", "DONE", 90), ("L", "DONE", 600),  # one L row: not enough
                ("M", "FAILED", 900)]
        for lane, status, minutes in rows:
            state_seed.seed_record("ledger", None, {"key": "K", "lane": lane, "status": status,
                                                    "minutes": str(minutes)})
        a = tc.analyze(self.plan([node("A"), node("B", lane="L"), node("C", estimate_hours=0.5)]),
                       tc.merge_settings({}))
        self.assertEqual(a["est"], {"A": 1.0, "B": 4.0, "C": 0.5})

    def test_the_cli_exit_codes(self):
        f = self.write_plan(self.plan([node("A"), node("B")], [edge("A", "B"), edge("B", "A")]))
        r = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "check", str(f)], capture_output=True, text=True,
                           env=self.env, timeout=120)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ERROR: cycle: A > B > A", r.stdout)
        r = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "status", "nope"], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 3)
        r = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "frob"], capture_output=True, text=True,
                           env=self.env, timeout=60)
        self.assertEqual(r.returncode, 2)


class Edges(Base):
    def rec_with(self, dep_flow="feature", **dep):
        plan = self.plan([node("A", flow=dep_flow), node("B")], [edge("A", "B")])
        self.campaign(plan)
        r = self.rec()
        r["nodes"]["A"].update(dep)
        return r

    def met(self, kind, dep_flow="feature", **dep):
        if dep.get("prs") and dep.get("status") != "DONE":
            dep.setdefault("prs_at", 1.0)  # read at this status (sync clears it on a status change)
        r = self.rec_with(dep_flow, **dep)
        return tc.edge_met(r, {"from": "A", "to": "B", "kind": kind})

    def pr(self, state, ci, n=12):
        return {"url": f"https://github.com/o/r/pull/{n}", "state": state, "ci": ci}

    def test_after_pr_and_stack(self):
        for kind in ("after-pr", "stack"):
            self.assertEqual(self.met(kind, status="DONE", prs_at=1.0), (True, ""))
            self.assertEqual(self.met(kind, status="CI-WAIT", prs=[self.pr("OPEN", "green")]), (True, ""))
            self.assertEqual(self.met(kind, status="CI-WAIT", prs=[self.pr("MERGED", "-")]), (True, ""))
            self.assertEqual(self.met(kind, status="CI-WAIT", prs=[self.pr("OPEN", "pending")]),
                             (False, f"{kind} A: PR #12 ci pending"))
            self.assertEqual(self.met(kind, status="CI-WAIT", prs=[self.pr("OPEN", "red")])[0], False)
            self.assertEqual(self.met(kind, status="CI-WAIT", prs=[self.pr("OPEN", "?")])[0], False)
            self.assertEqual(self.met(kind, status="RUNNING"), (False, f"{kind} A: no PR yet (RUNNING)"))
            # read before a status change: an open PR counts again only once read anew; merged ones need no read
            self.assertEqual(self.met(kind, status="RUNNING", prs=[self.pr("OPEN", "green")], prs_at=None),
                             (False, f"{kind} A: back at work (RUNNING); its PR is read again at its next stop"))
            self.assertEqual(self.met(kind, status="RUNNING", prs=[self.pr("MERGED", "-")], prs_at=None), (True, ""))

    def test_a_dependency_back_at_work_counts_its_green_pr_only_once_read_again(self):
        # A's PR was read green at CI-WAIT; then fleet resumed A for a review round (RUNNING) and it pushed: its
        # CI may be pending now. The old green reading must not start B on A's unfinished PR
        self.campaign(self.plan([node("A"), node("C"), node("B")], [edge("A", "B"), edge("C", "B")]))
        self.tick()
        u = "https://github.com/o/r/pull/1"
        self.fleet_set("A", status="CI-WAIT", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}])
        self.tick()
        self.assertEqual(self.rec()["nodes"]["A"]["prs"][0]["ci"], "green")
        self.fleet_set("A", status="RUNNING", pr_status=[{"url": u, "state": "OPEN", "ci": "pending"}])
        self.fleet_set("C", status="DONE")
        self.tick()
        self.tick()
        self.assertEqual(self.started(), ["A", "C"])  # never B on the stale green reading
        self.assertEqual(self.rec()["nodes"]["B"]["reason"],
                         "after-pr A: back at work (RUNNING); its PR is read again at its next stop")
        self.fleet_set("A", status="CI-WAIT")  # back at its stop, read again: green
        self.fleet_set("A", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}])
        self.tick()
        self.tick()
        self.assertEqual(self.started(), ["A", "C", "B"])

    def test_a_stack_on_a_done_dependency_with_no_pr_starts_on_the_base(self):
        # fleet's --stack-on (its --after) takes a DONE dependency only with a PR: it would queue B for ever
        self.assertEqual(self.met("stack", status="DONE", prs=[], prs_at=None), (False, "stack A: reading its PRs"))
        self.assertEqual(self.met("after-pr", status="DONE", prs=[], prs_at=None), (True, ""))
        plan = self.plan([node("A"), node("B")], [edge("A", "B", "stack")], cid="camp-2")
        self.campaign(plan)
        self.tick("camp-2")
        self.fleet_set("A", status="DONE")
        self.tick("camp-2")
        self.assertEqual(self.started(), ["A", "B"])
        self.assertNotIn("--stack-on", self.calls("start")[1])
        r = self.rec("camp-2")
        r["nodes"]["A"].update(prs=[self.pr("OPEN", "green")])
        self.assertIn("--stack-on", tc.start_argv(r, "B"))  # with a PR it stacks

    def test_a_stack_on_a_dependency_whose_prs_all_merged_starts_on_the_base(self):
        # A's PR merged before B could start (B also waited on C): A's work is in the base, so no --stack-on
        # (fleet would tell B that A's branch is not merged yet and build it on a branch that may be gone)
        plan = self.plan([node("A"), node("C"), node("B")], [edge("A", "B", "stack"), edge("C", "B")])
        self.campaign(plan)
        r = self.rec()
        for st in ("CI-WAIT", "DONE"):
            r["nodes"]["A"].update(status=st, prs=[self.pr("MERGED", "-"), self.pr("MERGED", "-", 13)], prs_at=1.0)
            argv = tc.start_argv(r, "B")
            self.assertNotIn("--stack-on", argv)
            self.assertIn("Campaign camp-1 note: this comes after A (https://github.com/o/r/pull/12).", argv[-1])
        r["nodes"]["A"]["prs"][1]["state"] = "OPEN"  # one still open: it stacks, and the note is the stack
        argv = tc.start_argv(r, "B")
        self.assertEqual(argv[argv.index("--stack-on") + 1], "A")
        self.assertNotIn("note: this comes after A", argv[-1])

    def test_no_checks_count_as_green_only_when_none_are_required(self):
        self.assertTrue(self.met("after-pr", status="CI-WAIT", prs=[self.pr("OPEN", "none")], required_checks=[])[0])
        ok, why = self.met("after-pr", status="CI-WAIT", prs=[self.pr("OPEN", "none")], required_checks=["build"])
        self.assertFalse(ok)
        self.assertIn("requires", why)

    def test_a_closed_pr_meets_no_edge(self):
        u = "https://github.com/o/r/pull/12"
        for kind in tc.EDGE_KINDS:
            self.assertEqual(self.met(kind, status="DONE", prs=[self.pr("CLOSED", "-")]),
                             (False, f"{kind} A: PR {u} closed"))

    def test_after_merge(self):
        u = "https://github.com/o/r/pull/12"
        self.assertEqual(self.met("after-merge", status="CI-WAIT", prs=[self.pr("OPEN", "green")]),
                         (False, f"after-merge A: waits for your merge of {u}"))
        self.assertEqual(self.met("after-merge", status="CI-WAIT", prs=[self.pr("OPEN", "pending")]),
                         (False, "after-merge A: PR #12 ci pending"))  # not your merge yet: its CI runs
        self.assertEqual(self.met("after-merge", status="DONE", prs=[self.pr("MERGED", "-")]), (True, ""))
        self.assertEqual(self.met("after-merge", status="DONE", prs=[], prs_at=1.0), (True, ""))
        self.assertFalse(self.met("after-merge", status="DONE", prs=[], prs_at=None)[0])

    def test_a_failed_dependency_meets_no_edge_whatever_its_last_prs(self):
        for kind in tc.EDGE_KINDS:
            for st in ("FAILED", "ABORTED"):
                ok, why = self.met(kind, status=st, prs=[self.pr("OPEN", "green")], prs_at=1.0)
                self.assertFalse(ok)
                self.assertTrue(why.startswith(f"{kind} A: {st}"), why)

    def test_a_failed_node_with_a_retry_held_does_not_start_its_dependents(self):
        self.campaign(self.plan([node("A"), node("C"), node("B")], [edge("A", "B", "stack"), edge("C", "B")]))
        self.tick()
        u = "https://github.com/o/r/pull/1"
        self.fleet_set("A", status="CI-WAIT", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}])
        self.tick()
        self.run_main("pause", "camp-1")  # holds A's automatic retry
        self.fleet_set("A", status="FAILED", reason="ci fix failed")
        self.fleet_set("C", status="DONE")
        self.tick()
        self.run_main("resume", "camp-1")
        with mock.patch.object(tc, "run_again", lambda *a, **k: None):
            self.tick()
        self.assertEqual(self.started(), ["A", "C"])  # never B on a failed A
        n = self.rec()["nodes"]["B"]
        self.assertEqual((n["status"], n["reason"]), ("PENDING", "stack A: FAILED, a retry is due"))

    def test_a_done_dependency_counts_only_once_its_prs_are_read_again(self):
        # PRs read at WAITING (none yet) say nothing of the DONE node: a failed read keeps the edge unmet
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B", "after-merge")]))
        self.tick()
        self.fleet_set("A", status="WAITING", task_state={"status": "WAITING-ON-JORGE", "stage": "SPEC",
                                                          "waiting": "esc.md"},
                       waiting_line="TEMPO WAITING: A SPEC /x/esc.md")
        self.tick()
        self.assertIsNotNone(self.rec()["nodes"]["A"]["prs_at"])
        u = "https://github.com/o/r/pull/9"
        self.fleet_set("A", status="DONE", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}])
        with mock.patch.object(tc, "fleet_one", lambda key: None):
            self.tick()
        self.assertEqual((self.st("B"), self.started()), ("PENDING", ["A"]))
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], "after-merge A: reading its PRs")
        self.tick()
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], f"after-merge A: waits for your merge of {u}")

    def test_a_workspace_dependency_needs_every_pr(self):
        prs = [self.pr("MERGED", "-", 5), self.pr("OPEN", "pending", 6)]
        self.assertEqual(self.met("after-pr", status="CI-WAIT", prs=prs), (False, "after-pr A: PR #6 ci pending"))
        prs[1] = self.pr("OPEN", "green", 6)
        self.assertTrue(self.met("after-pr", status="CI-WAIT", prs=prs)[0])
        self.assertFalse(self.met("after-merge", status="CI-WAIT", prs=prs)[0])

    def test_a_plan_dependency_is_met_at_done_and_a_skipped_one_always(self):
        for kind in tc.EDGE_KINDS:
            self.assertEqual(self.met(kind, "plan", status="DONE"), (True, ""))
            self.assertFalse(self.met(kind, "plan", status="RUNNING")[0])
            self.assertEqual(self.met(kind, status="SKIPPED"), (True, ""))


class Requests(Base):
    def test_request_text_and_fleet_argv(self):
        decided = ["Use the ExportService", "Keep the old API."]
        plan = self.plan([node("A"), node("B"), node("C", flow="bug", lane="S", decided=decided)],
                         [edge("A", "C"), edge("B", "C", "stack")], backend="tmux")
        self.campaign(plan)
        r = self.rec()
        pr = {"url": "https://github.com/o/r/pull/7", "state": "OPEN", "ci": "green"}
        r["nodes"]["A"].update(status="CI-WAIT", prs=[pr])
        r["nodes"]["B"].update(status="CI-WAIT", task="B")
        self.assertEqual(tc.start_argv(r, "C"), [
            "start", "C", "--repo", str(self.repo), "--flow", "bug", "--lane", "S", "--stack-on", "B",
            "--backend", "tmux", "--",
            "C do the thing Decided: Use the ExportService. Decided: Keep the old API. "
            "Campaign camp-1 note: this comes after A (https://github.com/o/r/pull/7)."])
        r["nodes"]["B"]["status"] = "SKIPPED"  # a stack onto a skipped node starts without --stack-on
        self.assertNotIn("--stack-on", tc.start_argv(r, "C"))
        r["nodes"]["A"].update(prs=[], task="T-9")
        self.assertIn("this comes after A (T-9).", tc.start_argv(r, "C")[-1])

    def test_a_node_starts_through_fleet_with_that_argv(self):
        self.campaign(self.plan([node("A", lane="S")]))
        self.tick()
        self.assertEqual(self.calls("start"), [["start", "A", "--repo", str(self.repo), "--flow", "feature",
                                                "--lane", "S", "--", "A do the thing"]])
        self.assertEqual(self.st("A"), "STARTING")
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")


class SlotLimits(Base):
    """#309: the repo cap counts this repo's workers; the optional machine-wide cap counts every holder."""

    def setUp(self):
        super().setUp()
        self.other = self.tmp / "other-project"
        subprocess.run(["git", "init", "-q", str(self.other)], check=True)
        self.machine_json = self.tmp / "no-machine.json"
        self.sessions = self.tmp / "cache" / "sessions"

    def cap_machine(self, n):
        self.machine_json.write_text(json.dumps({"max_sessions": n}))

    def theirs(self, key):
        self.fleet_set(key, repo=str(self.other))

    def admit_abc(self):
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), max_weight=10)
        self.tick()

    def test_the_machine_cap_counts_other_repos_and_hand_sessions(self):
        self.theirs("OTHER-1")
        hand = hand_session(self, self.sessions, "T-HAND")
        self.cap_machine(2)
        self.admit_abc()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.rec()["nodes"]["A"]["reason"],
                         "waits for a machine slot (2 of 2 busy), machine-wide limit: OTHER-1, T-HAND")
        hand.end()
        self.tick()
        self.assertEqual(self.started(), ["A"])

    def test_admit_counts_the_starts_of_the_tick(self):
        self.theirs("OTHER-1")
        hand_session(self, self.sessions, "T-HAND")
        self.cap_machine(3)
        self.admit_abc()
        self.assertEqual(self.started(), ["A"])
        self.assertEqual(self.rec()["nodes"]["B"]["reason"],
                         "waits for a machine slot (3 of 3 busy), machine-wide limit: OTHER-1, A, T-HAND")

    def test_admit_lists_the_processes_once_for_all_the_ready_nodes(self):
        self.theirs("OTHER-1")
        hand_session(self, self.sessions, "T-HAND")
        self.cap_machine(2)
        real, seen = tempo_procs.session_tasks, []
        with mock.patch.object(tempo_procs, "session_tasks", lambda: seen.append(1) or real()):
            self.admit_abc()
        self.assertEqual((self.started(), len(seen)), ([], 1))

    def test_a_node_that_waits_for_your_answer_counts_once_with_a_hand_session_on_its_task(self):
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")], [edge("A", "B")]))
        self.tick()
        self.ask("A")
        self.tick()
        hand_session(self, self.sessions, "T-X", fleet="A")
        self.cap_machine(1)
        rec = self.rec()
        self.assertEqual(tc.has_room(rec, "B", tc.fleet_records()),
                         (False, "waits for a machine slot (1 of 1 busy), machine-wide limit: A"))

    def shown_reason(self):
        return tc.status_body("camp-1")["campaigns"][0]["waves"][0][0]["reason"]

    def failed_and_held(self, holder):
        self.campaign(self.plan([node("A", lane="S")]))
        self.tick()
        self.fleet_set("A", status="FAILED", reason="tests red")
        holder()
        self.tick()
        self.tick()
        self.assertEqual(self.calls("resume"), [])
        return self.shown_reason()

    def retried_without_the_wait_in_its_words(self):
        self.tick()
        words = " ".join(self.calls("resume")[0])
        self.assertIn("tests red", words)
        self.assertNotIn("waits for", words)

    def test_a_retry_held_by_the_machine_cap_names_it_beside_the_failure(self):
        def holder():
            self.theirs("OTHER-1")
            self.cap_machine(1)
        self.assertEqual(self.failed_and_held(holder),
                         "tests red · waits for a machine slot (1 of 1 busy), machine-wide limit: OTHER-1")
        self.assertEqual(self.rec()["nodes"]["A"]["reason"], "tests red")
        self.machine_json.unlink()
        self.retried_without_the_wait_in_its_words()
        self.assertNotIn("waits for", self.shown_reason())

    def test_a_retry_held_by_the_repo_cap_names_it_beside_the_failure(self):
        self.cap = 1
        self.assertEqual(self.failed_and_held(lambda: self.fleet_set("MINE-1", repo=str(self.repo))),
                         "tests red · waits for a fleet slot (1 of 1 busy), repo limit: MINE-1")
        self.fleet_set("MINE-1", status="DONE")
        self.retried_without_the_wait_in_its_words()

    def test_a_waiting_nodes_own_session_counts_once_with_no_environment(self):
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")], [edge("A", "B")]))
        self.tick()
        self.ask("A")
        self.tick()
        state_seed.seed_record("fleet", "A", {"key": "A", "status": "WAITING"}, cache=self.tmp / "cache")
        hand_session(self, self.sessions, "T-RESUMED", args=worker_args("A"))  # its task carries no fleet key
        self.cap_machine(1)
        with no_environment():
            self.assertEqual(tc.has_room(self.rec(), "B", tc.fleet_records()),
                             (False, "waits for a machine slot (1 of 1 busy), machine-wide limit: A"))

    def test_a_queued_resume_of_a_held_retry_shows_the_wait_once(self):
        def holder():
            self.theirs("OTHER-1")
            self.cap_machine(1)
        self.failed_and_held(holder)
        self.assertTrue(self.rec()["nodes"]["A"]["retry_wait"])
        self.run_main("resume", "camp-1", "A", "go on")
        once = "your resume waits for admission (waits for a machine slot (1 of 1 busy), machine-wide limit: OTHER-1)"
        self.assertEqual(self.shown_reason(), once)
        self.tick()
        self.assertEqual(self.shown_reason(), once)
        self.assertNotIn("retry_wait", self.rec()["nodes"]["A"])

    def test_has_room_names_the_limit_and_the_holders(self):
        self.campaign(self.plan([node("A", lane="S")]))
        for k in ("MINE-1", "MINE-2", "MINE-3"):
            self.fleet_set(k, repo=str(self.repo))
        self.theirs("OTHER-1")
        self.cap_machine(1)
        self.assertEqual(tc.has_room(self.rec(), "A", tc.fleet_records()),
                         (False, "waits for a fleet slot (3 of 3 busy), repo limit: MINE-1, MINE-2, MINE-3"))
        self.cap = 9
        rec = {**self.rec(), "cap": 9}
        self.assertEqual(tc.has_room(rec, "A", tc.fleet_records()),
                         (False, "waits for a machine slot (4 of 1 busy), machine-wide limit: "
                                 "MINE-1, MINE-2, MINE-3, OTHER-1"))

    def test_without_a_machine_cap_other_repos_and_hand_sessions_hold_back_nothing(self):
        for k in ("OTHER-1", "OTHER-2", "OTHER-3"):
            self.theirs(k)
        hand_session(self, self.sessions, "T-HAND")
        self.admit_abc()
        self.assertEqual(self.started(), ["A", "B", "C"])

    def test_the_resume_at_a_reset_waits_for_a_machine_slot(self):
        self.campaign(self.plan([node("A", lane="S")]))
        self.tick()
        t0 = self.clock
        self.fleet_set("A", status="STALLED", reason="usage limit resets at X, past the 6 h cap",
                       limit_reset_at=t0 + 3600)
        self.tick()
        self.theirs("OTHER-1")
        self.cap_machine(1)
        self.at(t0 + 3601)
        self.tick()
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(self.rec()["nodes"]["A"]["reason"],
                         "waits for a machine slot (1 of 1 busy), machine-wide limit: OTHER-1")
        self.machine_json.unlink()
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])


class Admission(Base):
    def test_weights_cap_the_starts(self):
        self.campaign(self.plan([node(x) for x in "ABC"]), max_weight=4)
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        self.assertEqual(self.rec()["nodes"]["C"]["reason"], "waits for weight (w4+2 over 4)")
        self.fleet_set("A", status="DONE")
        self.tick()  # A's weight is free once fleet says DONE
        self.assertEqual(self.started(), ["A", "B", "C"])

    def test_fleet_free_slots_count_every_worker(self):
        self.fleet_set("OTHER-1", status="RUNNING")
        self.fleet_set("OTHER-2", status="BLOCKED")
        self.fleet_set("OTHER-3", status="CI-WAIT")  # holds no slot
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]))
        self.tick()
        self.assertEqual(self.started(), ["A"])
        self.assertEqual(self.rec()["nodes"]["B"]["reason"],
                         "waits for a fleet slot (3 of 3 busy), repo limit: OTHER-1, OTHER-2, A")
        self.assertEqual(tc.status_body()["campaigns"][0]["fleet"], {"busy": 2, "cap": 3})

    def test_an_orphaned_fleet_record_holds_no_slot(self):
        for k in ("OTHER-1", "OTHER-2", "OTHER-3"):  # stale after a crash: their fleet supervisors are dead
            self.fleet_set(k, status="RUNNING", shown="ORPHANED", worker_alive=False)  # and their workers ended
        self.campaign(self.plan([node("A", lane="S")]))
        self.tick()
        self.assertEqual(self.started(), ["A"])
        self.assertEqual(tc.status_body()["campaigns"][0]["fleet"], {"busy": 0, "cap": 3})

    def orphan_live(self, key):
        """#223: the node's fleet supervisor died (fleet shows ORPHANED) while its worker keeps running: the record
        still says RUNNING and nothing says the worker ended (its pid, here this test's own, is alive)."""
        self.fleet_set(key, status="RUNNING", shown="ORPHANED", terminal=f"t-{key}", pid=os.getpid())

    def test_an_orphaned_node_whose_worker_lives_keeps_its_weight(self):
        # #223: weight 4 of 4 at work, then every supervisor died; the workers still run
        self.campaign(self.plan([node(x) for x in "ABCD"]), max_weight=4)
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        self.tick()
        self.assertEqual((self.st("A"), self.st("B")), ("RUNNING", "RUNNING"))
        self.orphan_live("A")
        self.orphan_live("B")
        self.tick()
        self.assertEqual(self.started(), ["A", "B"], "C and D started while A and B's workers still run")
        r = self.rec()
        self.assertEqual([k for k in "AB" if tc.holds(r, r["nodes"][k])], ["A", "B"],
                         "an ORPHANED node with a live worker holds its weight")
        self.assertEqual(tc.held_weight(r), 4)

    def test_an_orphaned_node_whose_worker_lives_keeps_its_fleet_slot(self):
        # #223: the fleet cap (3) full with the campaign's own workers, then every supervisor died
        self.campaign(self.plan([node(x, lane="S") for x in "ABCD"]), max_weight=10)
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.tick()
        for k in "ABC":
            self.orphan_live(k)
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"], "D started past the fleet cap while 3 workers still run")
        self.assertIn("waits for a fleet slot (3 of 3 busy), repo limit: A, B, C", self.rec()["nodes"]["D"]["reason"])

    def test_an_orphaned_node_whose_worker_ended_frees_its_weight(self):
        self.campaign(self.plan([node(x) for x in "ABCD"]), max_weight=4)
        self.tick()
        self.tick()
        self.orphan_live("A")
        self.orphan_live("B")
        self.fleet_set("A", worker_alive=False)
        self.fleet_set("B", worker_alive=False)
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C", "D"])
        r = self.rec()
        self.assertEqual([k for k in "AB" if tc.holds(r, r["nodes"][k])], [])

    def test_an_orphaned_node_whose_worker_ended_frees_its_fleet_slot(self):
        self.campaign(self.plan([node(x, lane="S") for x in "ABCD"]), max_weight=10)
        self.tick()
        self.tick()
        for k in "ABC":
            self.orphan_live(k)
        self.fleet_set("A", worker_alive=False)
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C", "D"])
        self.assertEqual(tc.status_body()["campaigns"][0]["fleet"]["busy"], 2)  # B and C, read before D started

    def test_a_record_without_worker_alive_counts_as_alive(self):
        self.campaign(self.plan([node(x, lane="S") for x in "ABCD"]), max_weight=10)
        self.tick()
        self.tick()
        for k in "ABC":
            self.orphan_live(k)  # no worker_alive field
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])

    def test_status_counts_an_orphaned_node_as_running_only_while_its_worker_lives(self):
        self.campaign(self.plan([node(x) for x in "AB"]), max_weight=4)
        self.tick()
        self.tick()
        self.orphan_live("A")
        self.orphan_live("B")
        self.fleet_set("B", worker_alive=False)
        self.tick()
        body = tc.status_body()["campaigns"][0]
        self.assertEqual(body["counts"]["running"], 1)
        self.assertEqual(body["weight"]["used"], 2)

    def test_an_orphaned_node_that_waited_on_you_keeps_weight_and_slot_and_does_not_run(self):
        for read_first in (True, False):
            with self.subTest(question_read_first=read_first):
                cid = f"camp-{int(read_first)}"
                self.save_fleet({"records": {}})
                self.cap = 2
                keys = [f"{k}{int(read_first)}" for k in "ABC"]
                self.campaign(self.plan([node(k, lane="S") for k in keys], cid=cid), max_weight=10)
                self.tick(cid)
                a = keys[0]
                if read_first:
                    self.ask(a)
                    self.tick(cid)
                    self.assertEqual(self.rec(cid)["nodes"][a]["wait_kind"], "question")
                self.fleet_set(a, status="WAITING", shown="ORPHANED", terminal="t-A", pid=os.getpid(),
                               worker_alive=True)
                self.tick(cid)
                self.tick(cid)
                r = self.rec(cid)
                self.assertEqual(r["nodes"][a]["status"], "ORPHANED")
                self.assertEqual(r["nodes"][a]["wait_kind"], "question" if read_first else None)
                self.assertEqual(self.st(keys[2], cid), "READY")
                body = tc.status_body(cid)["campaigns"][0]
                self.assertEqual((body["weight"]["used"], body["counts"]["running"]), (2, 1))

    def test_only_a_wait_for_an_answer_holds_weight_and_a_slot(self):
        for wait, c_starts in (("gate-pr", True), ("merge", True), ("review", True), ("ci-wait", True),
                               ("no-line", False), ("question", False)):
            with self.subTest(wait):
                self.save_fleet({"records": {}})
                self.cap = 2
                cid = f"camp-{wait}"
                keys = [f"{k}-{wait}" for k in "ABC"]
                self.campaign(self.plan([node(k, lane="S") for k in keys], cid=cid), max_weight=10)
                self.tick(cid)
                self.wait_as(keys[0], wait)
                self.tick(cid)
                self.tick(cid)
                self.assertEqual(self.st(keys[2], cid), "RUNNING" if c_starts else "READY")
                self.assertEqual(tc.status_body(cid)["campaigns"][0]["weight"]["used"], 2)

    def test_a_heavy_node_waiting_on_a_question_keeps_its_weight_but_no_emulator(self):
        self.campaign(self.plan([node(x, lane="S", heavy=True) for x in "AB"]), max_emulators=1)
        self.tick()
        self.assertEqual(self.started(), ["A"])
        self.ask("A")
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        self.assertEqual(tc.status_body()["campaigns"][0]["weight"]["used"], 4)

    def test_hold_max_minutes_runs_while_every_held_node_waits_on_you(self):
        self.campaign(self.plan([node(x, lane="S") for x in "ABD"], [edge("D", "B")]), hold_max_minutes=1)
        t0 = self.clock
        self.tick()
        self.assertEqual(sorted(self.started()), ["A", "D"])
        self.ask("A")
        self.set_machine(free_pct=1)
        self.fleet_set("D", status="DONE")
        self.tick()
        self.assertNotIn("B", self.started())
        self.at(t0 + 61)
        self.tick()
        self.assertEqual(self.started()[2:], ["B"])
        self.assertIn("B: fleet start ok (held too long: started anyway)", tc.log_path("camp-1").read_text())

    def test_an_orphaned_ci_wait_node_holds_no_weight(self):
        self.campaign(self.plan([node(x) for x in "AB"]), max_weight=2)
        self.tick()
        self.fleet_set("A", status="CI-WAIT", shown="ORPHANED", terminal="t-A", pid=os.getpid(), worker_alive=True)
        self.tick()
        r = self.rec()
        self.assertFalse(tc.holds(r, r["nodes"]["A"]))
        self.assertEqual(self.started(), ["A", "B"])  # B fits: A holds nothing

    def test_an_orphaned_node_with_a_running_record_still_holds_its_weight(self):
        self.campaign(self.plan([node(x) for x in "AB"]), max_weight=2)
        self.tick()
        self.orphan_live("A")
        self.tick()
        r = self.rec()
        self.assertEqual(r["nodes"]["A"]["fleet_status"], "RUNNING")
        self.assertTrue(tc.holds(r, r["nodes"]["A"]))
        self.assertEqual(self.started(), ["A"])

    def test_the_waiting_nodes_of_a_full_orphaned_weight_say_they_wait_for_weight(self):
        # AC-1's reason, in a sibling of the reproduction test
        self.campaign(self.plan([node(x) for x in "ABCD"]), max_weight=4)
        self.tick()
        self.tick()
        self.orphan_live("A")
        self.orphan_live("B")
        self.tick()
        for k in "CD":
            self.assertTrue(self.rec()["nodes"][k]["reason"].startswith("waits for weight ("), k)
        self.assertEqual(self.rec()["nodes"]["C"]["reason"], "waits for weight (w4+2 over 4)")

    def limit_orphans(self, alive=True):
        self.campaign(self.plan([node(x, lane="S") for x in "ABCD"]), max_weight=10)
        self.tick()
        self.tick()
        self.fleet_set("A", status="LIMIT", shown="ORPHANED", terminal="t-A", pid=os.getpid(), worker_alive=alive)
        self.orphan_live("B")
        self.orphan_live("C")
        self.tick()

    def test_an_orphaned_limit_node_counts_its_slot_once(self):
        # F-2: parked at LIMIT, its supervisor died, its session lives: its slot is counted once, as before the crash
        self.limit_orphans()
        r = self.rec()
        self.assertEqual(r["nodes"]["A"]["status"], "ORPHANED")
        fl = tc.fleet_records()
        self.assertEqual(len(tc.slots_taken(r, fl)) - len(tc.slot_records(fl)), 1)

    def test_a_full_fleet_of_orphaned_workers_with_one_at_limit_keeps_a_ready_node_waiting(self):
        self.limit_orphans()
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertIn("waits for a fleet slot (3 of 3 busy), repo limit: A, B, C", self.rec()["nodes"]["D"]["reason"])

    def test_an_orphaned_limit_node_keeps_its_slot_whatever_its_probe_says(self):
        # a LIMIT worker comes back by design (fleet wakes it at the reset): its old process says nothing
        self.limit_orphans(alive=False)
        r = self.rec()
        fl = tc.fleet_records()
        self.assertEqual(len(tc.slots_taken(r, fl)) - len(tc.slot_records(fl)), 1)
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertIn("waits for a fleet slot (3 of 3 busy), repo limit: A, B, C", self.rec()["nodes"]["D"]["reason"])

    def test_an_orphaned_ci_wait_node_counts_as_running(self):
        self.campaign(self.plan([node("A")]), max_weight=2)
        self.tick()
        self.fleet_set("A", status="CI-WAIT", shown="ORPHANED", terminal="t-A", pid=os.getpid(), worker_alive=True)
        self.tick()
        self.assertEqual(tc.status_body()["campaigns"][0]["counts"]["running"], 1)

    def relaunch_orphans(self, alive):
        # F-1: sync reads RELAUNCH as RUNNING while the supervisor lives, so the orphan holds its weight too
        self.campaign(self.plan([node(x) for x in "ABC"]), max_weight=4)
        self.tick()
        self.tick()
        for k in "AB":
            self.fleet_set(k, status="RELAUNCH", shown="ORPHANED", terminal=f"t-{k}", pid=os.getpid(), worker_alive=alive)
        self.tick()
        r = self.rec()
        self.assertEqual(tc.held_weight(r), 4)
        self.assertEqual(r["nodes"]["C"]["reason"], "waits for weight (w4+2 over 4)")
        self.assertEqual(self.started(), ["A", "B"])

    def test_orphaned_nodes_stored_relaunch_keep_their_weight(self):
        self.relaunch_orphans(True)

    def test_orphaned_nodes_stored_relaunch_keep_their_weight_whatever_their_probe_says(self):
        self.relaunch_orphans(False)

    def stalled_orphan(self, alive):
        # F-3: stored STALLED with a usage limit reason, orphaned: the campaign resumes it; the probe says nothing
        self.campaign(self.plan([node(x, lane="S") for x in "ABCD"]), max_weight=10)
        self.tick()
        self.tick()
        self.fleet_set("A", status="STALLED", shown="ORPHANED", reason="usage limit resets at X, past the 6 h cap",
                       terminal="t-A", pid=os.getpid(), worker_alive=alive)
        self.orphan_live("B")
        self.orphan_live("C")
        self.tick()
        r = self.rec()
        self.assertEqual(r["nodes"]["A"]["status"], "ORPHANED")
        self.assertTrue(tc.holds(r, r["nodes"]["A"]))
        fl = tc.fleet_records()
        self.assertEqual(len(tc.slots_taken(r, fl)) - len(tc.slot_records(fl)), 1)
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertIn("waits for a fleet slot (3 of 3 busy), repo limit: A, B, C", r["nodes"]["D"]["reason"])

    def test_an_orphaned_stalled_node_the_campaign_resumes_holds_its_weight_and_reserves_a_slot(self):
        self.stalled_orphan(True)

    def test_an_orphaned_stalled_node_the_campaign_resumes_keeps_both_whatever_its_probe_says(self):
        self.stalled_orphan(False)

    def test_an_orphaned_heavy_node_keeps_a_heavy_ready_node_waiting_for_an_emulator(self):
        self.campaign(self.plan([node("A", lane="S", heavy=True), node("B", lane="S", heavy=True)]),
                      max_weight=10, max_emulators=1)
        self.tick()
        self.assertEqual(self.started(), ["A"])
        self.orphan_live("A")
        self.tick()
        r = self.rec()
        self.assertTrue(tc.holds(r, r["nodes"]["A"]))
        self.assertEqual(self.started(), ["A"])
        self.assertEqual(r["nodes"]["B"]["reason"], "waits: 1 emulators in use (max 1)")

    def test_an_orphaned_record_or_node_follows_its_stored_status(self):
        # the whole state table: (holds, slots kept beyond the records', busy, running) for each stored status and probe
        rows = [  # name, stored status (None: none kept), reason, expected for a worker that is not gone, and gone
            ("STARTING", "STARTING", "", (True, 0, True, True), (False, 0, False, False)),
            ("RUNNING", "RUNNING", "", (True, 0, True, True), (False, 0, False, False)),
            ("BLOCKED", "BLOCKED", "", (True, 0, True, True), (False, 0, False, False)),
            ("missing", None, "", (True, 0, True, True), (False, 0, False, False)),
            ("RELAUNCH", "RELAUNCH", "", (True, 0, True, True), (True, 0, True, True)),
            ("LIMIT", "LIMIT", "", (True, 1, False, True), (True, 1, False, True)),
            ("STALLED resumed", "STALLED", "usage limit resets at X, past the 6 h cap", (True, 1, False, False),
             (True, 1, False, False)),
            ("STALLED not resumed", "STALLED", "quiet", (False, 0, False, False), (False, 0, False, False)),
            ("QUEUED", "QUEUED", "", (True, 0, False, True), (True, 0, False, True)),
            ("WAITING", "WAITING", "", (True, 1, False, False), (True, 1, False, False)),
            ("CI-WAIT", "CI-WAIT", "", (False, 0, False, True), (False, 0, False, True)),
        ]
        self.campaign(self.plan([node("A", lane="S")]))
        for name, raw, reason, alive_row, gone_row in rows:
            for probe, want in (("true", alive_row), ("none", alive_row), ("absent", alive_row), ("false", gone_row)):
                with self.subTest(row=name, worker_alive=probe):
                    rec = self.rec()
                    n = rec["nodes"]["A"]
                    n.update(status="ORPHANED", fleet_status=raw, fleet_reason=reason, fleet_moves=1)
                    r = {"key": "A", "status": raw or "RUNNING", "line": "A  ORPHANED  A  -"}
                    if probe != "absent":
                        n["worker_alive"] = r["worker_alive"] = {"true": True, "none": None, "false": False}[probe]
                    else:
                        n.pop("worker_alive", None)
                    kept = len(tc.slots_taken(rec, [r])) - len(tc.slot_records([r]))
                    got = (tc.holds(rec, n), kept, bool(tc.slot_records([r])),
                           bool(tc.counts_running(rec, n)))
                    self.assertEqual(got, want)

    def test_an_account_limit_starts_nothing(self):
        self.fleet_set("OTHER", status="LIMIT", limit_until=self.clock + 600)
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.assertEqual(self.started(), [])
        r = self.rec()
        self.assertEqual(r["state"], "LIMIT")
        self.assertEqual(r["limit"]["window"], "account")
        self.assertTrue(r["reason"].startswith("account usage limit: fleet workers wait for the reset at "))

    def test_the_machine_holds_then_one_starts_after_hold_max_minutes(self):
        self.set_machine(free_pct=5)
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")]), hold_max_minutes=30)
        t0 = self.clock
        self.tick()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.rec()["hold"], "memory: 5% free (min 10)")
        self.assertEqual(self.rec()["nodes"]["A"]["reason"], "held: memory: 5% free (min 10)")
        self.at(t0 + 29 * 60)
        self.tick()
        self.assertEqual(self.started(), [])
        self.at(t0 + 31 * 60)
        self.tick()
        self.assertEqual(self.started(), ["A"])  # one only
        self.at(t0 + 62 * 60)
        self.tick()
        self.assertEqual(self.started(), ["A"])  # A holds weight now: no more until the hold ends
        self.set_machine(free_pct=50)
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        self.assertIsNone(self.rec()["hold"])

    def test_load_and_swap_growth_hold(self):
        s = tc.merge_settings({})
        self.assertEqual(tc.machine_hold({"load_per_cpu": 2.5}, s, [], 1000), "load: 2.5 per CPU (max 2)")
        t = 10000
        self.assertIsNone(tc.machine_hold({"swap_mb": 900}, s, [[t - 100, 0]], t))  # no sample 5 min old yet
        self.assertEqual(tc.machine_hold({"swap_mb": 900}, s, [[t - 400, 100], [t - 100, 800]], t),
                         "swap: grew 800 MB in 6 min (max 512)")
        self.assertIsNone(tc.machine_hold({"free_pct": 1, "swap_mb": 99999, "load_per_cpu": 99},
                                          tc.merge_settings({"min_free_pct": 0, "swap_growth_mb": 0, "max_load": 0}),
                                          [[t - 400, 0]], t))

    def test_macos_free_memory_is_free_inactive_and_speculative_pages(self):
        # #223: memory_pressure says 67% while vm_stat shows about 4% in free + inactive + speculative pages
        vm = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
              "Pages free:                               5169.\n"
              "Pages active:                           339591.\n"
              "Pages inactive:                          30000.\n"
              "Pages speculative:                       10000.\n")
        said = {"vm_stat": vm, "sysctl -n hw.memsize": str(16 * 2 ** 30) + "\n",
                "sysctl vm.swapusage": "vm.swapusage: total = 2048.00M  used = 595.75M  free = 1452.25M  (encrypted)\n",
                "memory_pressure": "System-wide memory free percentage: 67%\n"}

        def fake_run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, stdout=said.get(" ".join(cmd), ""), stderr="")
        env = {k: v for k, v in os.environ.items() if k != "TEMPO_CAMPAIGN_MACHINE"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(tc.sys, "platform", "darwin"), \
                mock.patch.object(tc.subprocess, "run", fake_run):
            m = tc.machine()
        self.assertEqual(m["free_pct"], 4)  # (5169 + 30000 + 10000) * 16384 / 16 GiB
        self.assertEqual(m["swap_mb"], 595)
        self.assertEqual(tc.machine_hold(m, tc.merge_settings({}), [], 1000), "memory: 4% free (min 10)")
        said.pop("vm_stat")  # a probe that fails leaves it unread: no hold from it
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(tc.sys, "platform", "darwin"), \
                mock.patch.object(tc.subprocess, "run", fake_run):
            self.assertIsNone(tc.machine()["free_pct"])

    def test_an_oversized_node_runs_alone(self):
        self.campaign(self.plan([node("A", lane="S"), node("BIG", weight=9)]))
        self.tick()
        self.assertEqual(self.started(), ["BIG"])  # on the critical path; nothing held, so it fits alone
        self.assertEqual(self.rec()["nodes"]["A"]["reason"], "waits for weight (w9+1 over 6)")
        self.fleet_set("BIG", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["BIG", "A"])

    def test_a_heavy_node_waits_for_running_emulators(self):
        self.set_machine(emulators=1)
        self.campaign(self.plan([node("H", heavy=True, heavy_why="emulator", priority=5), node("L", lane="S")]))
        self.tick()
        self.assertEqual(self.started(), ["L"])
        self.assertEqual(self.rec()["nodes"]["H"]["reason"], "waits: 1 emulators in use (max 1)")
        self.assertIsNone(self.rec()["hold"])  # L started: the emulator rule is no campaign hold
        self.set_machine(emulators=0)
        self.tick()
        self.assertEqual(self.started(), ["L", "H"])

    def test_heavy_nodes_count_against_max_emulators_before_their_emulator_runs(self):
        self.set_machine(emulators=0)
        self.campaign(self.plan([node("H1", heavy=True, lane="S"), node("H2", heavy=True, lane="S")]),
                      max_emulators=1)
        self.tick()
        self.assertEqual(self.started(), ["H1"])  # not both in one tick
        self.assertEqual(self.rec()["nodes"]["H2"]["reason"], "waits: 1 emulators in use (max 1)")
        self.tick()
        self.assertEqual(self.started(), ["H1"])  # H1 runs, its emulator not up yet: still one in use
        self.fleet_set("H1", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["H1", "H2"])

    def test_a_heavy_node_at_ci_wait_with_no_emulator_up_frees_the_emulator_slot(self):
        # issue #242: a heavy node past QA, parked at CI-WAIT on its PR, uses no device; with no emulator running
        # it must not hold the next heavy node
        self.set_machine(emulators=0)
        self.campaign(self.plan([node("H1", heavy=True, lane="S"), node("H2", heavy=True, lane="S")]),
                      max_emulators=1)
        self.tick()
        self.assertEqual(self.started(), ["H1"])
        # H1's worker runs on at CI-WAIT (watching its PR); fleet's line shows the stage
        self.fleet_set("H1", status="RUNNING", task_state={"status": "RUNNING", "stage": "CI-WAIT"})
        self.at(self.clock + 121)
        self.tick()
        self.assertIsNone(self.rec()["hold"])
        self.assertEqual(self.started(), ["H1", "H2"])

    def test_the_emulator_rule_is_a_hold_and_hold_max_minutes_overrides_it(self):
        self.set_machine(emulators=1)  # your own simulator counts too
        self.campaign(self.plan([node("H", heavy=True, lane="S")]), max_emulators=1, hold_max_minutes=30)
        t0 = self.clock
        self.tick()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.rec()["hold"], "emulators: 1 in use (max 1)")
        self.assertEqual(tc.watch_step({}, 0)[0], ["HOLD: camp-1 new starts held: emulators: 1 in use (max 1)"])
        self.at(t0 + 31 * 60)
        self.tick()
        self.assertEqual(self.started(), ["H"])
        self.assertEqual(self.rec()["nodes"]["H"]["reason"], "held too long: started anyway")

    def test_an_account_limit_is_never_overridden_and_ends_at_its_reset(self):
        t0 = self.clock
        self.fleet_set("OTHER", status="LIMIT", limit_until=t0 + 3 * 3600)
        self.campaign(self.plan([node("A")]), hold_max_minutes=30)
        self.assertEqual(self.tick(), 0.2)
        self.at(t0 + 120 * 60)
        self.tick()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.rec()["state"], "LIMIT")
        self.at(t0 + 3 * 3600 + 1)  # past the reset: fleet wakes its worker; the campaign runs again by itself
        self.tick()
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual(self.rec()["reason"], "resumed: the account's usage limit reset")
        self.assertEqual(self.started(), ["A"])

    def test_priority_then_the_critical_path_first(self):
        plan = self.plan([node("A", lane="S"), node("B", lane="S"), node("C", lane="L"), node("D", lane="S"),
                          node("E", lane="S", priority=3)], [edge("C", "D")])
        self.cap = 1
        self.campaign(plan, max_weight=1)
        self.tick()
        self.assertEqual(self.started(), ["E"])
        self.fleet_set("E", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["E", "C"])  # C > D is the critical path; C runs alone (weight 3)

    def test_a_paused_campaign_starts_nothing(self):
        self.campaign(self.plan([node("A")]))
        self.run_main("pause", "camp-1")
        self.tick()
        self.assertEqual(self.started(), [])
        self.run_main("resume", "camp-1")
        self.tick()
        self.assertEqual(self.started(), ["A"])


class SwapPressure(Base):
    """#289: used swap, not only its growth, holds starts; critical swap parks heavy and QA nodes."""

    def swap(self, pct):
        self.set_machine(swap_mb=160 * pct, ram_mb=16000)

    def running(self, **settings):
        self.swap(10)
        self.campaign(self.plan([node("H", heavy=True, lane="S"), node("L", lane="S"), node("H2", heavy=True, lane="S"),
                                 node("Q", lane="S")]), max_weight=12, max_emulators=0, **settings)
        self.cap = 4
        self.tick()

    def keys(self, verb):
        return [c[1] for c in self.calls(verb)]

    def test_full_swap_holds_new_starts_with_no_growth(self):
        self.swap(70)
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.rec()["hold"], "swap: 11200 MB used, 70% of memory (max 60)")
        self.swap(59)
        self.tick()
        self.assertEqual(self.started(), ["A"])

    def test_both_thresholds_at_zero_turn_the_level_rules_off(self):
        self.swap(150)
        self.campaign(self.plan([node("A")]), max_swap_pct=0, critical_swap_pct=0)
        self.tick()
        self.assertEqual(self.started(), ["A"])

    def test_critical_swap_parks_heavy_and_qa_nodes_once_and_brings_them_back_one_a_tick(self):
        self.cap = 4
        self.running()
        self.assertEqual(sorted(self.started()), ["H", "H2", "L", "Q"])
        self.fleet_set("Q", task_state={"status": "RUNNING", "stage": "QA"})
        self.swap(110)
        self.tick()
        self.assertEqual(sorted(self.keys("pause")), ["H", "H2", "Q"])
        self.assertEqual(self.rec()["hold"], "swap: 17600 MB used, 110% of memory (max 100)")
        for k in ("H", "H2", "Q"):
            self.fleet_set(k, status="PAUSED")
        self.tick()
        self.assertEqual(len(self.keys("pause")), 3)
        self.set_machine(swap_mb=None, ram_mb=16000)  # one failed probe ends nothing
        self.tick()
        self.assertEqual(self.keys("resume"), [])
        self.swap(80)  # under critical, not yet under max_swap_pct
        self.tick()
        self.assertEqual(self.keys("resume"), [])
        self.assertTrue(self.rec()["pressure"])
        self.swap(40)
        self.tick()
        self.assertEqual(len(self.keys("resume")), 1)
        self.assertIsNone(self.rec()["pressure"])
        self.tick()
        self.tick()
        self.assertEqual(sorted(self.keys("resume")), ["H", "H2", "Q"])

    def parked(self, **settings):
        self.running(**settings)
        self.swap(110)
        self.tick()
        for k in ("H", "H2"):
            self.fleet_set(k, status="PAUSED")
        self.tick()

    def test_swap_that_stays_under_critical_ends_the_episode_after_hold_max_minutes(self):
        self.parked(hold_max_minutes=30)
        self.swap(65)
        self.tick()
        self.at(self.clock + 29 * 60)
        self.tick()
        self.assertEqual(self.keys("resume"), [])
        self.at(self.clock + 120)
        self.tick()
        self.assertIsNone(self.rec()["pressure"])
        self.tick()
        self.assertEqual(sorted(self.keys("resume")), ["H", "H2"])

    def test_time_asleep_does_not_count_as_eased(self):
        self.parked(hold_max_minutes=30)
        self.swap(90)
        self.tick()
        self.slept += 3600
        self.at(self.clock + 3600)
        self.tick()
        self.assertTrue(self.rec()["pressure"])
        self.assertEqual(self.keys("resume"), [])

    def test_a_usage_limit_in_the_same_tick_keeps_the_swap_mark(self):
        import tempo_usage
        self.running()
        tempo_usage.store({"five_hour": {"used_pct": 96, "resets_at": self.clock + 7200}}, self.clock, "statusline")
        self.swap(110)
        self.tick()
        self.assertEqual([self.rec()["nodes"][k]["swap_paused"] for k in ("H", "H2")], [True, True])

    def test_with_max_swap_off_the_episode_ends_under_three_quarters_of_critical(self):
        self.parked(max_swap_pct=0)
        for pct in (99, 80):
            self.swap(pct)
            self.tick()
            self.assertEqual(self.keys("resume"), [])
        self.swap(70)
        self.tick()
        self.assertEqual(len(self.keys("resume")), 1)

    def test_a_node_the_user_resumed_drops_its_swap_mark(self):
        self.parked()
        with self.fleet_locked() as s:
            s["records"]["H"].pop("pause")
            s["records"]["H"]["status"] = "RUNNING"
        self.tick()
        self.assertIsNone(self.rec()["nodes"]["H"]["swap_paused"])

    def test_a_node_the_user_resumed_is_not_parked_again_in_the_same_episode(self):
        self.running()
        self.swap(110)
        self.tick()
        with self.fleet_locked() as s:
            s["records"]["H"].pop("pause")
        n = len(self.keys("pause"))
        self.tick()
        self.assertEqual(len(self.keys("pause")), n)

    def test_hold_max_minutes_starts_nothing_at_critical_swap(self):
        self.swap(110)
        self.campaign(self.plan([node("A")]), hold_max_minutes=1)
        self.tick()
        self.at(self.clock + 120)
        self.tick()
        self.assertEqual(self.started(), [])


class Sync(Base):
    def test_a_lost_start_goes_back_to_ready(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_drop("A")  # the start never made a record
        t0 = self.clock
        self.at(t0 + 60)
        self.tick()
        self.assertEqual(self.st("A"), "STARTING")
        self.at(t0 + 200)
        with mock.patch.object(tc, "start_node"):  # see it go back to READY before it is started again
            self.tick()
        self.assertEqual(self.st("A"), "READY")

    def test_a_node_whose_task_cannot_be_read_is_left_as_it_is(self):
        self.campaign(self.plan([node("A"), node("B")]))
        self.tick()
        self.tick()
        before = self.st("A")
        self.fleet_set("A", status="DONE", task_unreadable="cannot be read")
        self.fleet_set("B", status="DONE")
        self.tick()
        self.assertEqual((self.st("A"), self.st("B")), (before, "DONE"))

    def test_a_conflicting_node_whose_task_cannot_be_read_stops_no_tick(self):
        self.campaign(self.plan([node("A")]), delivery="per-node")
        self.tick()
        self.tick()
        self.wait_as("A", "merge")
        self.fleet_set("A", pr_status=[{"url": "https://github.com/o/r/pull/1", "state": "OPEN", "ci": "green",
                                        "merge": "conflicts"}])
        self.at(self.clock + 3600)  # its PRs are due a look
        busy = tempo_state.StoreError("the task cannot be read")
        with mock.patch.object(tc, "node_branches", side_effect=busy) as read:
            self.tick()  # it does not raise
        read.assert_called()
        self.assertIsNone(self.rec()["nodes"]["A"].get("conflicts"))

    def test_a_vanished_record_fails_the_node(self):
        self.campaign(self.plan([node("A")]), retries=0)
        self.tick()
        self.tick()
        self.fleet_drop("A")
        self.tick()
        self.assertEqual((self.st("A"), self.rec()["nodes"]["A"]["reason"]), ("FAILED", "fleet record gone"))

    def test_an_older_record_of_the_same_key_is_not_ours(self):
        self.fleet_set("A", status="DONE", created=self.clock - 3600)
        self.campaign(self.plan([node("A")]))
        r = self.rec()
        r["nodes"]["A"].update(status="STARTING", started_at=self.clock)
        tc._save(r)
        with mock.patch.object(tc, "start_node"):
            self.tick()
        self.assertEqual(self.st("A"), "STARTING")  # not DONE: that DONE is someone else's

    def test_a_plan_node_is_done_once_its_plan_is_written(self):
        # a real plan-only worker never turns DONE: it stops at GATE-PLAN (stage PLANNED, WAITING-ON-JORGE)
        self.campaign(self.plan([node("P", flow="plan"), node("B")], [edge("P", "B")]))
        self.tick()
        self.assertEqual(self.started(), ["P"])
        d = str(self.repo / ".tempo" / "P")
        self.fleet_set("P", status="WAITING", task_dir=d,  # the stage reaches the tick through fleet's line
                       task_state={"status": "WAITING-ON-JORGE", "stage": "PLANNED", "waiting": "plan.md"},
                       waiting_line=f"TEMPO WAITING: P PLANNED {d}/plan.md")
        self.tick()
        n = self.rec()["nodes"]["P"]
        self.assertEqual((n["status"], n["stage"]), ("DONE", "PLANNED"))
        self.assertIn("GATE-PLAN", n["reason"])
        self.assertEqual(self.started(), ["P", "B"])  # its edge is met
        self.assertEqual(tc.status_body()["campaigns"][0]["needs_you"], [])  # no question need for the gate
        # a later move of that worker (a build you asked for) is not the campaign's: P stays DONE
        self.fleet_set("P", status="RUNNING", task_state={"status": "RUNNING", "stage": "BUILD"})
        self.tick()
        self.assertEqual(self.st("P"), "DONE")
        self.assertEqual(len([c for c in self.calls("status") if c[1:2] == ["P"]]), 0)  # nothing to poll

    def test_a_plan_node_that_failed_at_planned_is_not_done(self):
        self.campaign(self.plan([node("P", flow="plan")]), retries=0)
        self.tick()
        self.fleet_set("P", status="FAILED", reason="boom", task_state={"status": "FAILED", "stage": "PLANNED"})
        self.tick()
        self.assertEqual(self.st("P"), "FAILED")

    def test_a_record_made_after_a_refused_start_is_not_ours(self):
        # A's `fleet start` was refused: it never had a worker. One started later under its key (by you, by hand)
        # is not adopted, by sync, a retry or a stop
        self.fleet_conf(refuse={"A": "the backend is unavailable"})
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), retries=1)
        with mock.patch.object(tc, "run_again"):
            self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["fleet_created"]), ("FAILED", None))
        self.fleet_conf(refuse={})
        self.at(self.clock + 600)
        self.fleet_set("A", status="RUNNING", created=self.clock)  # your own worker under the key
        with mock.patch.object(tc, "run_again"):
            self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["fleet_created"]), ("FAILED", None))
        self.assertFalse(tc.ours(n, self.fleet_state()["records"]["A"]))
        self.at(self.clock + 60)
        self.tick()  # the retry: a fresh start, which fleet refuses while your worker runs; it is never adopted
        self.assertEqual(self.started(), ["A", "A"])
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["fleet_created"], n["retries"]), ("FAILED", None, 1))
        self.assertIn("already in the fleet", n["reason"])
        self.tick()  # sync still leaves your worker alone; B is blocked by the failed A
        self.assertEqual((self.st("A"), self.st("B")), ("FAILED", "BLOCKED-BY"))
        self.run_main("stop", "camp-1")
        self.assertEqual(self.calls("stop"), [])  # your worker is never stopped
        self.assertEqual(self.fleet_state()["records"]["A"]["status"], "RUNNING")

    def test_a_hand_start_just_before_the_retry_is_not_adopted(self):
        # you start A by hand 3 s before the campaign's retry start: fleet refuses that start as already in the
        # fleet, which proves the record is not the campaign's, inside the -5 s margin too
        self.fleet_conf(refuse={"A": "backend unavailable"})
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), retries=1)
        with mock.patch.object(tc, "run_again"):
            self.tick()
        self.fleet_conf(refuse={})
        self.at(self.clock + 600)
        self.fleet_set("A", status="RUNNING", created=self.clock - 3)
        self.tick()
        self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["fleet_created"]), ("FAILED", None))
        self.run_main("stop", "camp-1")
        self.assertEqual(self.calls("stop"), [])
        self.assertEqual(self.fleet_state()["records"]["A"]["status"], "RUNNING")

    def test_a_record_made_long_after_a_lost_start_is_not_ours(self):
        # the supervisor died between its STARTING claim and `fleet start`; an hour later you start the key by
        # hand: that record is not this start's
        n = {"status": "STARTING", "started_at": 1000.0, "fleet_created": None}
        self.assertTrue(tc.ours(n, {"created": 1002.0}))
        self.assertTrue(tc.ours(n, {"created": 996.0}))
        self.assertFalse(tc.ours(n, {"created": 1000.0 + 3600}))
        self.assertFalse(tc.ours(n, {"created": 990.0}))

    def test_a_start_that_failed_late_but_saved_its_record_is_followed(self):
        self.campaign(self.plan([node("A")]))
        real = tc.fleet

        def late(*a, **kw):  # the record is saved, then the call fails (a timeout, a launch error)
            r = real(*a, **kw)
            return subprocess.CompletedProcess(r.args, 127, "", "timed out") if a[0] == "start" else r
        with mock.patch.object(tc, "fleet", late):
            self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual(n["status"], "STARTING")
        self.assertIsNotNone(n["fleet_created"])
        self.tick()
        self.assertEqual((self.st("A"), self.started()), ("RUNNING", ["A"]))

    def test_pr_status_and_the_question_are_read_through_fleet(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        self.tick()
        q = str(self.repo / ".tempo" / "A" / "esc-1.md")
        self.fleet_set("A", status="WAITING", task_dir=str(self.repo / ".tempo" / "A"),
                       task_state={"status": "WAITING-ON-JORGE", "stage": "SPEC", "waiting": "esc-1.md"},
                       waiting_line=f"TEMPO WAITING: A SPEC {q}",
                       pr_status=[{"url": "https://github.com/o/r/pull/3", "state": "OPEN", "ci": "pending"}])
        self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["wait_kind"], n["question"], n["stage"]), ("WAITING", "question", q, "SPEC"))
        self.assertEqual(n["prs"][0]["ci"], "pending")
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], "after-pr A: PR #3 ci pending")
        reads = len([c for c in self.calls("status") if c[1] == "A"])
        self.tick()  # nothing moved: no new read before pr_poll_seconds
        self.assertEqual(len([c for c in self.calls("status") if c[1] == "A"]), reads)
        self.at(self.clock + 121)
        self.tick()
        self.assertEqual(len([c for c in self.calls("status") if c[1] == "A"]), reads + 1)

    def test_a_merge_wait_and_a_gate_pr(self):
        j = {"task_state": {"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md"},
             "waiting_line": "TEMPO WAITING: A CI-WAIT /r/.tempo/A/pr.md"}
        self.assertEqual(tc.question_of(j, "WAITING"), ("merge", None))
        j["task_state"]["stage"] = "PR"
        self.assertEqual(tc.question_of(j, "WAITING"), ("gate-pr", "/r/.tempo/A/pr.md"))
        self.assertEqual(tc.question_of(j, "RUNNING"), (None, None))
        self.assertEqual(tc.question_of(j, "CI-WAIT"), (None, None))  # a GATE-PR is only asked at WAITING
        j["task_state"]["stage"] = "CI-WAIT"
        self.assertEqual(tc.question_of(j, "CI-WAIT"), ("merge", None))  # a headless worker parked at your merge

    def test_a_headless_worker_parked_at_your_merge_is_a_merge_need(self):
        # fleet's merge_watch keeps a headless worker whose green PR waits on you at CI-WAIT, not WAITING
        self.campaign(self.plan([node("A")]), delivery="per-node")
        self.tick()
        u = "https://github.com/o/r/pull/12"
        self.fleet_set("A", status="CI-WAIT", pr_status=[{"url": u, "state": "OPEN", "ci": "pending"}])
        self.tick()
        self.assertEqual(tc.status_body()["campaigns"][0]["needs_you"], [])
        self.fleet_set("A", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}],
                       task_state={"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md"})
        self.at(self.clock + 121)
        self.tick()  # read again though nothing waits on A: its status did not move
        need = tc.status_body()["campaigns"][0]["needs_you"]
        self.assertEqual([(x["kind"], x["node"], x["pr"], x["actions"]) for x in need], [("merge", "A", u, [])])
        self.assertEqual(tc.watch_step({}, 0)[0][-1], f"NEEDS YOU: camp-1 merge: A {u}")


class Failures(Base):
    def test_one_automatic_retry_by_resume_then_dependents_are_blocked(self):
        self.campaign(self.plan([node("A"), node("B"), node("C"), node("D")], [edge("A", "B"), edge("B", "C")]))
        self.tick()
        self.assertEqual(self.started(), ["A", "D"])
        self.tick()
        self.fleet_set("A", status="FAILED", reason="tests fail")
        self.tick()
        self.assertEqual(self.calls("resume")[-1][:3], ["resume", "A", "--"])
        self.assertIn("after it failed: tests fail", self.calls("resume")[-1][3])
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["retries"], n["reason"]), ("STARTING", 1, "automatic retry 1"))
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")
        self.fleet_set("A", status="FAILED", reason="tests fail again")
        self.tick()
        self.assertEqual(len(self.calls("resume")), 1)  # retries used
        r = self.rec()
        self.assertEqual([r["nodes"][x]["status"] for x in "ABCD"], ["FAILED", "BLOCKED-BY", "BLOCKED-BY", "RUNNING"])
        self.assertEqual(r["nodes"]["C"]["blocked_by"], "A")
        kinds = [x["kind"] for x in tc.status_body()["campaigns"][0]["needs_you"]]
        self.assertEqual(kinds, ["failed", "blocked-by", "blocked-by"])
        self.fleet_set("D", status="DONE")
        self.tick()
        self.assertEqual(self.rec()["state"], "PARTIAL")
        self.assertTrue(Path(self.rec()["summary"]).exists())

    def test_the_retry_words_open_with_the_retry_key(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_set("A", status="FAILED", reason="tests fail")
        self.tick()
        self.assertTrue(self.calls("resume")[-1][3].startswith("retry: The campaign retries this task after it failed: tests fail"),
                        self.calls("resume"))

    def test_an_automatic_retry_waits_for_admission(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_set("A", status="FAILED", reason="tests fail")
        self.run_main("pause", "camp-1")
        self.tick()
        self.assertEqual((self.calls("resume"), self.st("A")), ([], "FAILED"))  # PAUSED starts nothing
        self.run_main("resume", "camp-1")
        self.set_machine(free_pct=5)
        self.tick()
        self.assertEqual(self.calls("resume"), [])  # a machine hold
        self.set_machine()
        for k in "XYZ":
            self.fleet_set(k, status="RUNNING")
        self.tick()
        self.assertEqual(self.calls("resume"), [])  # no free fleet slot
        for k in "XYZ":
            self.fleet_drop(k)
        self.tick()
        self.assertEqual(len(self.calls("resume")), 1)
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["retries"], n["reason"]), ("STARTING", 1, "automatic retry 1"))

    def test_a_pause_while_a_retry_reads_fleet_holds_it(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_set("A", status="FAILED", reason="tests fail")
        real, paused = tc.fleet_one, []

        def fleet_one(key):  # you pause while the retry reads A's fleet record
            if not paused:
                paused.append(1)
                self.run_main("pause", "camp-1")
            return real(key)
        with mock.patch.object(tc, "fleet_one", fleet_one):
            self.tick()
        self.assertEqual(paused, [1])
        self.assertEqual((self.rec()["state"], self.st("A"), self.calls("resume")), ("PAUSED", "FAILED", []))
        self.assertEqual(self.rec()["nodes"]["A"]["retries"], 0)

    def test_a_retry_started_fresh_never_stacks_on_a_failed_dependency(self):
        self.campaign(self.plan([node("S"), node("D")], [edge("S", "D", "stack")]))
        self.tick()
        u = "https://github.com/o/r/pull/1"
        self.fleet_set("S", status="CI-WAIT", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}])
        self.tick()
        self.assertEqual(self.calls("start")[-1][:2], ["start", "D"])
        self.assertIn("--stack-on", self.calls("start")[-1])
        tc.update("camp-1", lambda r: r["nodes"]["S"].update(retries=1))  # S's retries are used
        self.fleet_set("S", status="FAILED", reason="boom")
        self.fleet_set("D", status="FAILED", reason="tests fail")
        self.fleet_conf(resume_fails=True)
        self.tick()  # D's retry: fleet resume refused, then a fresh start, which must not stack on a FAILED S
        self.assertEqual(self.started(), ["S", "D"])
        self.assertEqual((self.st("D"), self.rec()["nodes"]["D"]["reason"]), ("PENDING", "stack S: FAILED"))
        self.tick()
        self.assertEqual((self.st("D"), self.rec()["nodes"]["D"]["blocked_by"]), ("BLOCKED-BY", "S"))

    def test_a_capped_campaign_retries_nothing(self):
        self.campaign(self.plan([node("A")]), max_usd=5)
        self.tick()
        self.fleet_set("A", status="FAILED", runs=[{"start": 1, "usd": 6.0}])
        self.tick()
        self.assertEqual((self.rec()["state"], self.st("A"), self.calls("resume")), ("CAPPED", "FAILED", []))

    def test_a_resume_refused_gives_a_fresh_start_and_keeps_the_usd(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_set("A", status="FAILED", runs=[{"start": 1, "usd": 1.5}])
        self.fleet_conf(resume_fails=True)
        self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["usd_prior"], n["retries"]), (1.5, 1))
        self.assertEqual(self.started(), ["A", "A"])  # READY, then admitted in the same tick
        self.at(self.clock + 1)
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")
        self.fleet_set("A", runs=[{"start": 2, "usd": 2.0}])
        self.tick()
        self.assertEqual(tc.status_body()["campaigns"][0]["usd"], 3.5)

    def test_a_gone_record_keeps_the_usd_it_spent(self):
        self.campaign(self.plan([node("A"), node("B")]), max_usd=5)
        self.tick()
        self.fleet_set("A", runs=[{"start": 1, "usd": 4.0}])
        self.tick()
        self.assertEqual(tc.status_body()["campaigns"][0]["usd"], 4.0)
        self.fleet_drop("A")
        self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["usd_prior"], n["retries"]), (4.0, 1))
        self.assertEqual(tc.status_body()["campaigns"][0]["usd"], 4.0)

    def test_a_retry_of_a_closed_pr_clears_it_until_the_node_parks_again(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        self.tick()
        u = "https://github.com/o/r/pull/1"
        self.fleet_set("A", status="DONE", pr_status=[{"url": u, "state": "CLOSED", "ci": "green"}])
        self.tick()
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], f"after-pr A: PR {u} closed")
        self.assertIn("NODE: camp-1/A READY it starts when admission lets it", self.run_main("retry", "camp-1", "A"))
        # a closed PR is redone from a fresh start, never resumed: a resumed DONE task says it is done and stops
        self.assertEqual(self.calls("resume"), [])
        self.tick()
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(self.started(), ["A", "A"])
        self.assertIn(f"Campaign camp-1 note: an earlier PR for this, {u}, was closed without a merge",
                      self.calls("start")[1][-1])
        c = tc.status_body()["campaigns"][0]
        self.assertEqual(c["needs_you"], [])
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], "after-pr A: no PR yet (RUNNING)")

    def test_a_refused_start_fails_with_fleets_reason_and_is_retried(self):
        self.fleet_conf(refuse={"A": "task A in /r is RUNNING at BUILD: resume it instead"})
        self.campaign(self.plan([node("A")]))
        with mock.patch.object(tc, "run_again"):
            self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual(n["status"], "FAILED")
        self.assertEqual(n["reason"], "fleet start refused: tempo_fleet: task A in /r is RUNNING at BUILD: resume it "
                                      "instead")
        self.fleet_conf(refuse={})
        self.tick()
        self.assertEqual((self.st("A"), self.rec()["nodes"]["A"]["retries"]), ("STARTING", 1))
        self.assertEqual(self.started(), ["A", "A"])

    def test_retry_resets_the_count_and_unblocks_dependents(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), retries=0)
        self.tick()
        self.fleet_set("A", status="FAILED", reason="boom")
        self.tick()
        self.assertEqual(self.st("B"), "BLOCKED-BY")
        out = self.run_main("retry", "camp-1", "B", "--now")  # a BLOCKED-BY node: its failed blocker runs again
        self.assertIn("retrying A", out)
        self.assertIn("NODE: camp-1/A STARTING", out)
        self.assertEqual(self.st("B"), "PENDING")
        self.assertEqual(self.rec()["nodes"]["A"]["retries"], 0)
        self.run_main("retry", "camp-1", "B", code=1)  # B is PENDING now

    def test_retry_by_default_waits_for_admission_and_unblocks_dependents(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), retries=0)
        self.tick()
        self.fleet_set("A", status="FAILED", reason="boom")
        self.tick()
        out = self.run_main("retry", "camp-1", "B")
        self.assertIn("NODE: camp-1/A READY it starts when admission lets it", out)
        self.assertEqual((self.st("A"), self.st("B"), self.calls("resume")), ("READY", "PENDING", []))
        self.assertEqual(self.rec()["nodes"]["A"]["retries"], 0)

    def test_a_tick_during_your_retry_does_not_run_the_node_twice(self):
        self.campaign(self.plan([node("A"), node("B")]))  # B runs on: the campaign stays live
        self.tick()
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(retries=1))
        self.fleet_set("A", status="FAILED", reason="boom")
        self.tick()
        self.assertEqual(self.st("A"), "FAILED")  # retries used: final
        created = self.rec()["nodes"]["A"]["fleet_created"]
        real, ticked = tc.fleet, []

        def fleet(*args, **kw):
            if args[0] == "resume" and not ticked:
                ticked.append(1)
                self.tick()  # the supervisor's tick lands while fleet resumes the node for you
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", fleet):
            self.assertIn("NODE: camp-1/A STARTING", self.run_main("retry", "camp-1", "A", "--now"))
        self.assertEqual(len(self.calls("resume")), 1)
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["retries"], n["fleet_created"]), ("STARTING", 0, created))
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")
        self.assertEqual(self.started(), ["A", "B"])  # never a fresh start over the live worker

    def test_a_tick_runs_your_queued_retry_once(self):
        self.campaign(self.plan([node("A"), node("B")]), retries=0)
        self.tick()
        self.fleet_set("A", status="FAILED", reason="boom")
        self.tick()
        self.run_main("retry", "camp-1", "A")
        self.tick()
        self.tick()
        self.assertEqual((len(self.calls("resume")), self.st("A"), self.started()), (1, "RUNNING", ["A", "B"]))

    def test_skip_meets_the_edges_and_warns_per_dependent(self):
        self.campaign(self.plan([node("A"), node("B"), node("C")], [edge("A", "B", "stack"), edge("A", "C")]),
                      retries=0)
        self.tick()
        self.run_main("skip", "camp-1", "A", code=1)  # live: needs --stop
        out = self.run_main("skip", "camp-1", "A", "--stop")
        self.assertIn(["stop", "A"], self.calls("stop"))
        self.assertIn("NODE: camp-1/A SKIPPED", out)
        self.assertIn("WARN: B depends on A (stack): its edge now counts as met", out)
        self.assertIn("WARN: C depends on A (after-pr): its edge now counts as met", out)
        self.tick()
        starts = self.calls("start")
        self.assertEqual([c[1] for c in starts], ["A", "B", "C"])
        self.assertNotIn("--stack-on", starts[1])

    def test_skip_stop_never_loses_a_worker_whose_fleet_start_still_runs(self):
        # the supervisor took A (STARTING) and its `fleet start` is still in its checks: fleet has no record yet
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        r = self.rec()
        r["nodes"]["A"].update(status="STARTING", started_at=self.clock, reason="starting")
        tc._save(r)
        with mock.patch.object(tc, "sup_alive", lambda rec: True):
            out = self.run_main("skip", "camp-1", "A", "--stop", code=1)
            self.assertIn("A is being started by the fleet now; try again in a minute", out)
            self.assertEqual(self.st("A"), "STARTING")
            self.run_main("replan", "camp-1", self.write_plan(self.plan([node("B")]), "next.json"), "--stop",
                          code=1)
            self.assertEqual(sorted(self.rec()["nodes"]), ["A", "B"])  # nothing applied
            self.at(self.clock + tc.START_LOST_S + 1)  # that long with no record: the start was lost
            self.assertIn("STOP: A never reached the fleet", self.run_main("skip", "camp-1", "A", "--stop"))
        self.assertEqual(self.st("A"), "SKIPPED")
        self.assertEqual(self.calls("stop"), [])

    def test_skip_never_writes_over_a_start_the_supervisor_claimed_meanwhile(self):
        self.campaign(self.plan([node("A")]))
        r = self.rec()
        r["nodes"]["A"].update(status="READY")
        tc._save(r)
        real = tc.update
        raced = []

        def racing(cid, fn):  # the supervisor takes A between skip's read and its write
            if not raced:
                raced.append(1)
                real(cid, lambda x: x["nodes"]["A"].update(status="STARTING", started_at=self.clock))
            return real(cid, fn)
        with mock.patch.object(tc, "update", racing):
            out = self.run_main("skip", "camp-1", "A", code=1)
        self.assertIn("A changed meanwhile (now STARTING)", out)
        self.assertEqual(self.st("A"), "STARTING")

    def test_stop_ends_the_workers_unless_kept(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        self.tick()
        out = self.run_main("stop", "camp-1")
        self.assertIn("CAMPAIGN: camp-1 STOPPED", out)
        self.assertEqual(self.calls("stop"), [["stop", "A"]])
        r = self.rec()
        self.assertEqual((r["nodes"]["A"]["status"], r["nodes"]["B"]["status"]), ("ABORTED", "PENDING"))
        self.assertIsNone(self.tick())
        self.campaign(self.plan([node("A")], cid="camp-2"))
        self.tick("camp-2")
        self.run_main("stop", "camp-2", "--keep-workers")
        self.assertEqual(self.calls("stop"), [["stop", "A"]])

    def test_a_failed_fleet_stop_leaves_the_node_live_and_stop_tries_again(self):
        self.campaign(self.plan([node("A"), node("B")]))
        self.tick()
        real = tc.fleet

        def fleet(*args, **kw):
            if args[0] == "stop" and args[1] == "A":
                return subprocess.CompletedProcess(args, 127, "", "timed out after 120 seconds")
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", fleet):
            out = self.run_main("stop", "camp-1", code=1)
        self.assertIn("WARN: A: fleet stop failed (timed out after 120 seconds); its worker may still run", out)
        r = self.rec()
        self.assertEqual((r["state"], r["nodes"]["A"]["status"], r["nodes"]["B"]["status"]),
                         ("STOPPED", "STARTING", "ABORTED"))
        out = self.run_main("stop", "camp-1")  # again: only A is stopped now
        self.assertEqual(self.calls("stop")[-1], ["stop", "A"])
        self.assertEqual(self.st("A"), "ABORTED")
        self.assertIn("already STOPPED", self.run_main("stop", "camp-1"))

    def test_stop_with_a_start_cut_off_puts_the_node_back(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_drop("A")  # the stop killed `fleet start` before fleet saved its record
        self.assertEqual(self.st("A"), "STARTING")
        out = self.run_main("stop", "camp-1")
        self.assertIn("STOP: A never reached the fleet", out)
        self.assertEqual((self.st("A"), self.calls("stop")), ("READY", []))
        self.assertIn("already STOPPED", self.run_main("stop", "camp-1"))

    def test_a_sigterm_during_a_fleet_call_ends_the_supervisor_after_it(self):
        real_run = subprocess.run
        self.addCleanup(tc._TERM.update, asked=False, in_fleet=0)

        def run(*args, **kw):
            tc._term()  # SIGTERM lands while `fleet start` runs: it is not cut off
            return real_run(*args, **kw)
        with mock.patch.object(tc.subprocess, "run", run):
            with self.assertRaises(SystemExit):
                tc.fleet("start", "A", "--", "do it")
        self.assertEqual(self.started(), ["A"])
        self.assertIn("A", self.fleet_state()["records"])

    def test_node_commands_never_reach_a_worker_the_campaign_did_not_start(self):
        self.campaign(self.plan([node("A"), node("B")]))
        self.tick()
        self.tick()
        self.fleet_set("A", status="DONE")
        self.tick()
        for k in "AB":  # each key used again by a plain fleet worker after the campaign's worker ended
            self.fleet_drop(k)
            self.fleet_set(k, status="RUNNING", created=self.clock + 100)
        out = self.run_main("resume", "camp-1", "A", "--", "more", code=1)
        self.assertIn("A in the fleet is not A's worker", out)
        self.run_main("answer", "camp-1", "B", "--", "x", code=1)
        self.assertEqual((self.calls("resume"), self.calls("answer")), ([], []))
        out = self.run_main("stop", "camp-1")  # B still shows RUNNING in the record: its key is not its worker
        self.assertIn("STOP: B has no worker of this campaign in the fleet", out)
        self.assertEqual(self.calls("stop"), [])
        self.assertEqual((self.st("A"), self.st("B")), ("DONE", "ABORTED"))

    def test_answer_and_node_resume_go_to_fleet(self):
        self.campaign(self.plan([node("A"), node("B")]))
        self.tick()
        out = self.run_main("answer", "camp-1", "A", "--", "use", "--the-flag")
        self.assertEqual(self.calls("answer"), [["answer", "A", "--", "use --the-flag"]])
        self.assertIn("A  RUNNING", out)
        self.run_main("resume", "camp-1", "B", "--", "go", "on")
        self.assertEqual(self.calls("resume"), [["resume", "B", "--", "go on"]])
        self.run_main("resume", "camp-1", "A")
        self.assertEqual(self.calls("resume")[-1], ["resume", "A"])
        self.fleet_set("A", status="DONE")
        self.tick()
        out = self.run_main("resume", "camp-1", "A", code=1)  # fleet would relaunch the finished task
        self.assertIn("A is DONE: nothing to resume", out)
        self.assertEqual(len(self.calls("resume")), 2)
        self.campaign(self.plan([node("A"), node("Z")], [edge("A", "Z")], cid="camp-3"))
        self.run_main("answer", "camp-3", "Z", "--", "x", code=1)  # not started
        self.run_main("answer", "camp-3", "NOPE", "--", "x", code=3)


    def test_answer_and_node_resume_drop_the_notify_line(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        out = self.run_main("answer", "camp-1", "A", "--", "use it")
        self.assertNotIn("NOTIFY:", out)
        self.assertEqual(out.strip().splitlines()[-1], "SENT: A %d chars to tmux:t" % len("/tempo:resume A use it"))
        out = self.run_main("resume", "camp-1", "A", "--", "go on")
        self.assertNotIn("NOTIFY:", out)
        self.assertEqual(out.strip().splitlines()[-1], "SENT: A %d chars to tmux:t" % len("/tempo:resume A go on"))
        out = self.run_main("resume", "camp-1", "A")  # no words: no SENT line, still no NOTIFY line
        self.assertNotIn("NOTIFY:", out)
        # the supervisor's own calls carry no switch: fleet's start still prints its NOTIFY line to it
        r = tc.fleet("start", "Q-1", "--repo", self.repo)
        self.assertIn("NOTIFY:", r.stdout)


class RetryByYou(Base):
    """#253: a retry by you waits for admission; --now starts it at once."""

    def failed_a(self, *others, status="ABORTED", **settings):
        self.campaign(self.plan([node("A"), *(others or [node("B")])]), retries=0, **settings)
        self.tick()
        self.fleet_set("A", status=status, reason="boom")
        self.tick()

    def resumed(self):
        return [c for c in self.calls("resume") if c[1] == "A"]

    def a(self):
        return self.rec()["nodes"]["A"]

    def usage(self, pct=97, resets_in=3 * 86400):
        tempo_usage.store({"seven_day": {"used_pct": pct, "resets_at": self.clock + resets_in}}, self.clock,
                          "statusline")

    def test_a_fleet_list_read_earlier_keeps_a_queued_retry(self):
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), retries=0, max_weight=10)
        self.tick()
        self.tick()

        def meanwhile():
            self.fleet_set("B", status="ABORTED", reason="boom")
            self.tick()
            self.run_main("retry", "camp-1", "B")
        with self.inside(("status", "C", "--json"), meanwhile):
            self.run_main("resume", "camp-1", "C", "--", "x")
        self.tick()
        self.tick()
        self.assertEqual([c[1] for c in self.calls("resume")], ["C", "B"])

    def test_a_queued_retry_the_fleet_never_took_runs_again(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        real, lost = tc.fleet, []

        def never(*args, **kw):
            if args[0] == "resume":
                lost.append(1)
            if args[0] == "resume" or (lost and args[0] == "status"):
                return subprocess.CompletedProcess(args, 127, "", "timed out")
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", never):
            self.tick()
        self.assertEqual((lost, self.resumed()), ([1], []))
        self.at(self.clock + tc.START_LOST_S + 1)
        self.tick()
        self.tick()
        self.assertEqual(len(self.resumed()), 1)

    def test_a_retry_queued_as_the_campaign_ends_is_run(self):
        self.cap = 1
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")]), retries=0)
        self.tick()
        self.fleet_set("A", status="ABORTED", reason="boom")
        self.tick()
        self.fleet_set("B", status="DONE")
        self.fleet_set("OTHER", status="RUNNING")
        with self.before_write("end", lambda: self.run_main("retry", "camp-1", "A")):
            self.assertIsNotNone(self.tick())
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.fleet_set("OTHER", status="DONE")
        self.tick()
        self.assertEqual(len(self.resumed()), 1)

    def test_a_retry_that_meets_a_stop_is_refused(self):
        for extra, write in (((), "queue"), (("--now",), "claim")):
            with self.subTest(write):
                self.save_fleet({"records": {}})
                self.state_file.with_name(self.state_file.name + ".calls").unlink(missing_ok=True)
                self.failed_a()
                with self.before_write(write, lambda: self.run_main("stop", "camp-1")):
                    self.run_main("retry", "camp-1", "A", *extra, code=1)
                self.assertEqual(self.resumed(), [])

    def test_a_retry_at_a_full_fleet_waits_for_a_free_slot(self):
        for status in ("ABORTED", "FAILED"):
            with self.subTest(status):
                self.save_fleet({"records": {}})
                self.cap = 2
                self.state_file.with_name(self.state_file.name + ".calls").unlink(missing_ok=True)
                self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), retries=0)
                self.tick()
                self.fleet_set("A", status=status, reason="boom")
                self.tick()
                self.tick()
                self.assertEqual((self.st("B"), self.st("C")), ("RUNNING", "RUNNING"))
                out = self.run_main("retry", "camp-1", "A")
                self.assertIn("NODE: camp-1/A READY it starts when admission lets it", out)
                self.tick()
                self.assertEqual(self.resumed(), [])
                self.fleet_set("B", status="DONE")
                self.tick()
                self.assertEqual(len(self.resumed()), 1)

    def test_a_retry_whose_weight_does_not_fit_waits(self):
        self.failed_a(node("B", weight=4), max_weight=4)
        self.tick()
        self.assertEqual(self.st("B"), "RUNNING")
        self.run_main("retry", "camp-1", "A")
        self.tick()
        self.tick()
        self.assertEqual(self.resumed(), [])
        self.assertIn("waits for weight", self.a()["reason"])
        self.fleet_set("B", status="DONE")
        self.tick()
        self.assertEqual(len(self.resumed()), 1)

    def test_the_queued_retry_runs_fleet_resume_with_the_failure(self):
        self.failed_a()
        created = self.a()["fleet_created"]
        self.run_main("retry", "camp-1", "A")
        self.assertEqual((self.a()["status"], self.a()["fleet_created"], self.resumed()), ("READY", created, []))
        self.tick()
        self.assertEqual(self.a()["status"], "STARTING")
        words = self.resumed()[0][-1]
        self.assertIn("after it failed: boom.", words)
        self.assertNotIn("admission", words)
        self.assertEqual((self.a().get("retry_queued"), self.a().get("retry_reason"), self.a()["retries"]),
                         (None, None, 0))

    def test_a_queued_retry_you_skip_during_the_tick_stays_skipped(self):
        self.failed_a(node("B"), node("C"))
        self.fleet_set("B", status="ABORTED", reason="boom")
        self.tick()
        self.run_main("retry", "camp-1", "A")
        self.run_main("retry", "camp-1", "B")
        real, skipped = tc.fleet, []

        def fleet(*args, **kw):
            if args[0] == "resume" and not skipped:
                skipped.append(args[1])
                other = "B" if args[1] == "A" else "A"
                skipped.append(other)
                self.run_main("skip", "camp-1", other)  # while the supervisor resumes the first one
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", fleet):
            self.tick()
        first, other = skipped
        self.assertEqual(self.st(other), "SKIPPED")
        self.assertEqual([c[1] for c in self.calls("resume")], [first])

    def test_a_retry_in_a_usage_limit_says_it_waits_and_runs_after_the_reset(self):
        self.failed_a()
        self.usage(resets_in=3600)
        self.tick()
        out = self.run_main("retry", "camp-1", "A")
        self.assertIn("NODE: camp-1/A READY waits: the campaign is LIMIT (", out)
        self.assertIn("); it starts when admission lets it", out)
        self.assertTrue(self.a()["reason"].startswith("waits: the campaign is LIMIT ("))
        self.tick()
        self.assertEqual((self.st("A"), self.resumed()), ("READY", []))
        self.at(self.clock + 3601)
        self.usage(pct=1)  # the running worker's status line reports after the reset
        self.tick()
        self.assertEqual((self.st("A"), len(self.resumed())), ("STARTING", 1))

    def test_now_goes_over_the_weight_cap(self):
        self.failed_a(node("B", weight=4), max_weight=4)
        out = self.run_main("retry", "camp-1", "A", "--now")
        self.assertIn("NODE: camp-1/A STARTING fleet resumed it", out)
        self.assertEqual((self.st("A"), len(self.resumed())), ("STARTING", 1))

    def test_now_goes_through_a_usage_limit(self):
        self.failed_a()
        self.usage()
        self.tick()
        out = self.run_main("retry", "camp-1", "A", "--now")
        self.assertIn("NODE: camp-1/A STARTING", out)
        self.assertEqual((self.rec()["state"], len(self.resumed())), ("LIMIT", 1))

    def test_now_after_a_plain_retry_starts_it_at_once(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        self.run_main("retry", "camp-1", "A", code=1)  # queued: a plain retry has nothing to add
        out = self.run_main("retry", "camp-1", "A", "--now")
        self.assertIn("NODE: camp-1/A STARTING", out)
        self.assertEqual(len(self.resumed()), 1)
        self.assertIn("after it failed: boom.", self.resumed()[0][-1])

    def test_now_leaves_a_queued_fresh_start_to_admission(self):
        self.failed_a()
        r = self.rec()
        r["nodes"]["A"]["prs"] = [{"url": "https://github.com/o/r/pull/7", "state": "CLOSED", "ci": "-"}]
        tc._save(r)
        self.run_main("retry", "camp-1", "A")
        self.assertEqual((self.st("A"), self.a()["retry_queued"]), ("READY", "fresh"))
        before = self.a()
        out = self.run_main("retry", "camp-1", "A", "--now")
        self.assertIn("NODE: camp-1/A READY it starts when admission lets it", out)
        self.assertEqual((self.a(), self.resumed(), self.started()), (before, [], ["A", "B"]))
        self.tick()
        self.assertEqual((self.started(), self.a()["retry_queued"]), (["A", "B", "A"], None))

    def test_now_refuses_what_retry_refuses(self):
        self.failed_a()

        def refused(nid, want):
            before = len(self.calls("resume") + self.calls("start") + self.calls("stop"))
            out = self.run_main("retry", "camp-1", nid, "--now", code=1)
            self.assertIn(want, out)
            self.assertEqual(len(self.calls("resume") + self.calls("start") + self.calls("stop")), before)
        refused("B", "B is RUNNING")
        tc.update("camp-1", lambda r: r.update(replanning={"pid": os.getpid(), "at": self.clock}))
        refused("A", "a replan of camp-1 is being applied")
        tc.update("camp-1", lambda r: r.update(replanning=None, state="STOPPED"))
        refused("A", "camp-1 is STOPPED")

    def test_a_queued_node_resumed_by_hand_is_followed(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        tc.update("camp-1", lambda r: r.update(state="PAUSED", reason="paused by you"))
        self.fleet_set("A", status="RUNNING", reason=None)
        self.tick()
        self.assertEqual((self.st("A"), self.a()["retry_queued"], self.resumed()), ("RUNNING", None, []))

    def test_a_queued_node_counts_as_started_for_a_replan(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        rec = self.rec()
        new = json.loads(json.dumps(rec["plan"]))
        for field in ("key", "request"):
            with self.subTest(field):
                self.assertIn("A has started", tc.replan_refusal(rec, new, {"A": [field]}, set()) or "")

    def test_a_queued_node_whose_record_is_deleted_starts_fresh(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        self.fleet_drop("A")
        self.tick()
        self.assertEqual((self.started(), self.resumed(), self.a()["retry_queued"]), (["A", "B", "A"], [], None))


class FailedRead(Base):
    """A `status KEY` that fails settles nothing: only a read, or fleet saying it has no such worker, does."""

    failed_a, resumed, a = RetryByYou.failed_a, RetryByYou.resumed, RetryByYou.a

    def unread(self, key="A", after=None):
        """`status <key> --json` fails as for an unreadable record; after: only once that verb was called."""
        real, seen = tc.fleet, []

        def fleet(*args, **kw):
            if args[0] == after:
                seen.append(1)
            if args[:2] == ("status", key) and (after is None or seen):
                return subprocess.CompletedProcess(args, 1, "", f"tempo_fleet: cannot read {key}.json\n")
            return real(*args, **kw)
        return mock.patch.object(tc, "fleet", fleet)

    def missed(self, key="A"):
        real = tc.fleet_records

        def records():
            return [r for r in real() if r["key"] != key]
        return mock.patch.object(tc, "fleet_records", records)

    def test_a_queued_retry_stays_queued_until_the_read_works(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        with self.unread():
            self.tick()
        self.assertEqual((self.st("A"), self.a()["retry_queued"], self.resumed(), self.started()),
                         ("READY", "resume", [], ["A", "B"]))
        self.assertEqual(self.a()["reason"], "waits: fleet could not be read for A")
        self.tick()
        self.assertEqual((self.st("A"), len(self.resumed())), ("STARTING", 1))

    def test_a_live_node_missed_by_the_list_and_unread_keeps_its_status(self):
        self.campaign(self.plan([node("A")]), retries=0)
        self.tick()
        self.tick()
        with self.missed(), self.unread():
            self.tick()
        self.assertEqual(self.st("A"), "RUNNING")

    def test_a_lost_start_is_not_declared_while_the_key_cannot_be_read(self):
        self.campaign(self.plan([node("A")]))
        r = self.rec()
        r["nodes"]["A"].update(status="STARTING", started_at=self.clock - tc.START_LOST_S - 1)
        tc._save(r)
        with self.unread():
            self.tick()
        self.assertEqual((self.st("A"), self.started()), ("STARTING", []))

    def late_start(self):
        """`fleet start` exits non-zero after it saved its record."""
        real = tc.fleet

        def fleet(*args, **kw):
            r = real(*args, **kw)
            if args[0] == "start":
                return subprocess.CompletedProcess(args, 1, "", "tempo_fleet: cannot read A.json\n")
            return r
        return mock.patch.object(tc, "fleet", fleet)

    def test_a_start_that_fails_and_cannot_be_read_back_waits_for_its_worker(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), retries=1)
        with self.late_start(), self.unread():
            self.tick()
        self.assertEqual((self.st("A"), self.a()["fleet_created"], self.started()), ("STARTING", None, ["A"]))
        self.assertIn("fleet could not be read: waiting to see its worker", self.a()["reason"])
        self.tick()
        self.tick()
        self.assertEqual((self.st("A"), self.st("B"), self.started()), ("RUNNING", "PENDING", ["A"]))
        self.assertIsNotNone(self.a()["fleet_created"])

    def test_skip_of_a_start_that_cannot_be_read_is_refused(self):
        self.campaign(self.plan([node("A")]))
        r = self.rec()
        r["nodes"]["A"].update(status="STARTING", started_at=self.clock - tc.START_LOST_S - 1)
        tc._save(r)
        with self.unread(), mock.patch.object(tc, "sup_alive", lambda rec: True):
            out = self.run_main("skip", "camp-1", "A", "--stop", code=1)
        self.assertIn("fleet could not be read", out)
        self.assertEqual(self.st("A"), "STARTING")

    def test_retry_now_with_a_failing_read_is_refused(self):
        self.failed_a()
        with self.unread():
            out = self.run_main("retry", "camp-1", "A", "--now", code=1)
        self.assertIn("fleet could not be read for A; nothing sent", out)
        self.assertEqual((self.st("A"), self.resumed(), self.started()), ("ABORTED", [], ["A", "B"]))

    def test_a_refused_resume_that_cannot_be_read_back_starts_no_fresh_worker(self):
        self.failed_a()
        self.fleet_conf(resume_fails=True)
        with self.unread(after="resume"):
            out = self.run_main("retry", "camp-1", "A", "--now", code=1)
        self.assertIn("fleet resume was sent for A and could not be confirmed (fleet could not be read)", out)
        self.assertNotIn("nothing sent", out)
        self.assertEqual((self.st("A"), self.started()), ("STARTING", ["A", "B"]))
        self.assertIsNotNone(self.a()["retry_moves"])

    def test_retry_now_takes_a_queued_retry_that_went_back_to_pending(self):
        self.campaign(self.plan([node("Z"), node("A"), node("B")], [edge("Z", "A")]), retries=0)
        self.tick()
        self.fleet_set("Z", status="DONE")
        self.tick()
        self.tick()
        self.fleet_set("A", status="ABORTED", reason="boom")
        self.tick()
        self.run_main("retry", "camp-1", "A")
        r = self.rec()
        r["nodes"]["Z"].update(status="RUNNING", prs=[])  # the edge into A is unmet again
        self.fleet_set("Z", status="RUNNING")
        tc._save(r)
        self.tick()
        self.assertEqual((self.st("A"), self.a()["retry_queued"]), ("PENDING", "resume"))
        self.run_main("retry", "camp-1", "A", code=1)
        out = self.run_main("retry", "camp-1", "A", "--now")
        self.assertIn("NODE: camp-1/A STARTING", out)
        self.assertEqual(len(self.resumed()), 1)

    def test_a_queued_fresh_start_or_skipped_node_is_not_locked_for_a_replan(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        rec = self.rec()
        new = json.loads(json.dumps(rec["plan"]))
        for name, fields in (("fresh", {"retry_queued": "fresh", "fleet_created": None}),
                             ("skipped", {"status": "SKIPPED"})):
            with self.subTest(name):
                got = json.loads(json.dumps(rec))
                got["nodes"]["A"].update(fields)
                self.assertIsNone(tc.replan_refusal(got, new, {"A": ["request"]}, {"A"}))


class SupervisorUnreadable(Base):
    def test_the_supervisor_survives_a_record_it_cannot_open(self):
        self.campaign(self.plan([node("A")]))
        real, raised, ticked = tc.load, [], []

        def load(cid):
            if not raised:
                raised.append(1)
                raise tempo_os.Unreadable("cannot read campaign.json")
            return real(cid)

        def tick(cid):
            ticked.append(1)

        real_update = tc.update
        me = os.getpid()
        real_update("camp-1", lambda r: r.update(supervisor_pid=me))
        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        with mock.patch.object(tc, "load", load), mock.patch.object(tc, "tick", tick), \
                mock.patch.object(tc, "sleep", lambda s: None):
            self.assertEqual(tc.supervise("camp-1"), 0)
        self.assertEqual((raised, ticked), ([1], [1]))
        self.assertIn("cannot read campaign.json", tc.log_path("camp-1").read_text())

    def test_the_watcher_skips_a_poll_it_cannot_read(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.tick()  # A is RUNNING: the watcher has a line to print
        real, raised = tc.records, []

        def records(unreadable=None):
            if not raised:
                raised.append(1)
                raise tempo_os.Unreadable("cannot read campaign.json")
            return real(unreadable)
        out = io.StringIO()
        with mock.patch.object(tc, "records", records), mock.patch.object(tc, "sleep", lambda s: None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tc.watch(once=True), 0)
        self.assertEqual(raised, [1])
        self.assertIn("NODE: camp-1/A RUNNING", out.getvalue())


class UnreadableRecords(Base):
    """AC-71: a record that cannot be read is never one that is gone."""

    def two(self):
        self.campaign(self.plan([node("A")]))
        self.campaign(self.plan([node("B")], cid="camp-2"))
        state_seed.break_record("campaign", "camp-2")

    def left_behind(self):
        """A campaign.json an older TEMPO wrote that the store has no record in use for, cut in half."""
        state_seed.mark_imported(group="campaign")
        path = self.tmp / "cache" / "campaigns" / "camp-2" / "campaign.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{", encoding="utf-8")
        return path

    def test_status_names_it_and_goes_on_with_the_others(self):
        self.two()
        out = self.run_main("status")
        self.assertIn("CAMPAIGN: camp-1", out)
        self.assertRegex(out, r"CAMPAIGN: camp-2 UNREADABLE  .*; the stored record is damaged: `.* stop camp-2`")
        self.assertNotIn("CAMPAIGN: none", out)
        self.assertIn("CAMPAIGN: camp-2 UNREADABLE", self.run_main("status", "camp-2"))
        self.run_main("status", "camp-2", "--json", code=1)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(tc.main(["status", "--json"]), 0)
        self.assertEqual([(c["id"], c["state"] == "UNREADABLE") for c in json.loads(out.getvalue())["campaigns"]],
                         [("camp-1", False), ("camp-2", True)])
        self.assertIn("CAMPAIGN: camp-2 UNREADABLE", err.getvalue())

    def test_status_names_a_file_the_store_has_no_record_for(self):
        path = self.left_behind()
        out = self.run_main("status")
        self.assertIn(f"CAMPAIGN: camp-2 UNREADABLE  {path}: run ", out)
        self.assertIn("repair the file first", out)

    def test_start_with_its_id_is_refused_before_anything_is_written(self):
        path = self.left_behind()
        f = self.write_plan(self.plan([node("A")], cid="camp-2"))
        out = self.run_main("start", f, code=1)
        self.assertIn(str(path), out)
        self.assertFalse(f.with_name("plan.md").exists())
        self.assertEqual((path.read_text(encoding="utf-8"), self.calls()), ("{", []))

    def test_start_of_a_stored_record_that_cannot_be_read_is_refused(self):
        self.two()
        f = self.write_plan(self.plan([node("B")], cid="camp-2"), "again.json")
        self.run_main("start", f, code=1)
        self.assertFalse(f.with_name("plan.md").exists())
        self.assertEqual(self.started(), [])

    def test_no_supervisor_ends_or_restarts_a_campaign_for_it(self):
        self.two()
        real, slept = tc.sleep, []

        def sleep(seconds):
            slept.append(seconds)
            if len(slept) > 2:
                raise KeyboardInterrupt
        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        with mock.patch.object(tc, "sleep", sleep), self.assertRaises(KeyboardInterrupt):
            tc.supervise("camp-2")
        self.assertIn("trying again", tc.log_path("camp-2").read_text())
        self.assertIn("REPAIR: nothing orphaned", self.run_main("repair"))
        self.assertEqual(self.started(), [])

    def test_the_watcher_says_it_once_and_keeps_what_it_reported(self):
        self.campaign(self.plan([node("A")]))
        self.campaign(self.plan([node("B")], cid="camp-2"))
        mem = {}
        self.tick("camp-2")
        self.tick("camp-2")
        tc.watch_step(mem, 0)
        reported = json.loads(json.dumps(mem["camp-2"]))
        state_seed.break_record("campaign", "camp-2")
        lines, live = tc.watch_step(mem, 0)
        self.assertEqual([x.split()[:3] for x in lines], [["CAMPAIGN:", "camp-2", "UNREADABLE"]])
        self.assertTrue(live)
        self.assertEqual(tc.watch_step(mem, 0)[0], [])
        self.assertEqual({k: v for k, v in mem["camp-2"].items() if k != "unread"}, reported)

    def test_a_watcher_memory_that_cannot_be_read_is_not_an_empty_one(self):
        self.campaign(self.plan([node("A")]))
        state_seed.seed_record("watcher", "campaign", {"pid": 1})
        state_seed.break_record("watcher", "campaign")
        with self.assertRaises(tempo_state.StoreError):
            tc.watch_file()

    def test_a_watcher_starts_beside_a_memory_file_the_store_lacks(self):
        self.campaign(self.plan([node("A")]))
        state_seed.mark_imported(group="campaign")
        left = self.tmp / "cache" / "campaigns" / "watcher.state"
        left.parent.mkdir(parents=True, exist_ok=True)
        left.write_text("{}", encoding="utf-8")
        out = io.StringIO()
        with mock.patch.object(tc, "sleep", self.pass_time), contextlib.redirect_stdout(out):
            self.assertEqual(tc.watch(max_s=1), 0)
        self.assertIn("since", tc.watch_file())


class Store(Base):
    """AC-37: the records and nodes in the store, one row per node."""

    def node_rows(self):
        with tempo_state._backend().read() as db:
            return {r["node_key"]: r for r in db.all("SELECT node_key, value, updated_at FROM campaign_nodes")}

    def test_a_write_changes_only_the_nodes_that_differ(self):
        self.campaign(self.plan([node("B"), node("A")]))
        before = self.node_rows()
        time.sleep(0.01)
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(reason="x"))
        after = self.node_rows()
        self.assertEqual(after["B"], before["B"])
        self.assertNotEqual(after["A"], before["A"])
        self.assertEqual(list(tc.load("camp-1")["nodes"]), ["A", "B"])

    def test_two_node_changes_at_once_are_both_kept(self):
        self.campaign(self.plan([node("A"), node("B")]))
        threads = [threading.Thread(target=tc.update, args=("camp-1", lambda r, n=n: r["nodes"][n].update(reason=n)))
                   for n in ("A", "B")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([n["reason"] for n in tc.load("camp-1")["nodes"].values()], ["A", "B"])

    def test_a_start_with_the_id_of_an_ended_campaign_keeps_the_ended_one(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r.update(state="STOPPED"))
        self.run_main("start", self.write_plan(self.plan([node("B")])))
        self.assertEqual(list(tc.load("camp-1")["nodes"]), ["B"])
        with tempo_state._backend().read() as db:
            rows = db.all("SELECT replaced_at FROM campaigns")
            self.assertEqual(len(db.all("SELECT node_key FROM campaign_nodes")), 2)
        self.assertEqual(sorted(r["replaced_at"] is None for r in rows), [False, True])

    def test_the_summary_is_written_outside_the_write_and_again_when_the_record_changed(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="DONE"))
        real, seen = tc.write_summary, []

        def write_summary(rec):
            if not seen:  # a write of its own: it would wait for itself inside another one
                tc.update("camp-1", lambda r: r.update(title="Changed meanwhile"))
            seen.append(rec.get("title"))
            return real(rec)
        with mock.patch.object(tc, "write_summary", write_summary):
            self.assertIsNone(self.tick())
        rec = tc.load("camp-1")
        self.assertEqual((seen, rec["state"]), (["Camp", "Changed meanwhile"], "DONE"))
        self.assertIn("Changed meanwhile", Path(rec["summary"]).read_text(encoding="utf-8"))

    def test_a_node_whose_taking_is_refused_starts_nothing(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="READY"))
        with mock.patch.object(tempo_state, "change_record", side_effect=tempo_state.StoreError("busy")), \
                self.assertRaises(tempo_state.StoreError):
            tc.start_node("camp-1", "A")
        self.assertEqual(self.started(), [])

    def test_a_stop_and_a_watcher_are_leases(self):
        self.campaign(self.plan([node("A")]))
        held = []

        def stop(a):
            held.append(tempo_state.leased("campaign-stop:camp-1"))
            return 0
        with mock.patch.object(tc, "stop_campaign", stop):
            self.run_main("stop", "camp-1")
        real = tc.watch_step

        def step(mem, since, only=None):
            held.append(tempo_state.leased(f"campaign-watch:{only or 'all'}"))
            return real(mem, since, only)
        with mock.patch.object(tc, "watch_step", step), mock.patch.object(tc, "sleep", self.pass_time), \
                contextlib.redirect_stdout(io.StringIO()):
            tc.watch(once=True, max_s=1)
            tc.watch(once=True, max_s=1, cid="camp-1")
        self.assertEqual({x and x["pid"] for x in held}, {os.getpid()})
        self.assertIsNone(tempo_state.leased("campaign-watch:all"))


class UnknownCost(Base):
    """A cost that cannot be read is unknown, never none."""

    def running(self, **settings):
        self.campaign(self.plan([node(x) for x in "ABC"]), max_weight=4, **settings)
        state_seed.seed_record("usd", "A", {"sessions": {"s1": 1.5}})
        self.tick()
        self.tick()
        self.assertEqual((self.rec()["nodes"]["A"]["usd"], self.started()), (1.5, ["A", "B"]))
        state_seed.break_record("usd", "A")

    def test_the_node_keeps_its_cost_and_the_tick_goes_on(self):
        self.running()
        self.fleet_set("A", status="DONE")
        self.tick()
        self.tick()
        rec = self.rec()
        self.assertEqual((rec["nodes"]["A"]["status"], rec["nodes"]["A"]["usd"]), ("DONE", 1.5))
        self.assertEqual(self.started(), ["A", "B", "C"])  # no max_usd: nothing is held
        said = [x for x in tc.log_path("camp-1").read_text().splitlines() if "cost of A cannot be read" in x]
        self.assertEqual(len(said), 1, said)

    def test_with_max_usd_no_node_starts_while_a_cost_is_unknown(self):
        self.running(max_usd=100)
        self.fleet_set("A", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        self.assertIn("cost unknown: A", self.rec()["hold"])
        self.assertIn("cost unknown: A", self.rec()["nodes"]["C"]["reason"])
        state_seed.drop_record("usd", "A")
        state_seed.seed_record("usd", "A", {"sessions": {"s1": 2.0}})
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertEqual(self.rec()["nodes"]["A"]["usd"], 2.0)


class UnknownCostEnds(Base):
    """The mark of an unknown cost goes once the cost can be read, whatever became of the node."""

    def broken(self, *nodes, **settings):
        self.campaign(self.plan(list(nodes)), max_weight=4, **settings)
        state_seed.seed_record("usd", "A", {"sessions": {"s1": 1.5}})
        self.tick()
        self.tick()
        state_seed.break_record("usd", "A")

    def mend(self):
        state_seed.drop_record("usd", "A")
        state_seed.seed_record("usd", "A", {"sessions": {"s1": 2.0}})

    def cleared(self):
        self.mend()
        self.tick()
        self.tick()
        rec = self.rec()
        self.assertNotIn("usd_unknown", rec["nodes"]["A"])
        self.assertNotIn("cost unknown", rec["hold"] or "")

    def test_a_plan_node_that_is_done(self):
        self.broken(node("A", flow="plan"), node("C"), max_usd=100)
        self.fleet_set("A", status="DONE")
        self.tick()
        self.assertEqual((self.st("A"), "usd_unknown" in self.rec()["nodes"]["A"]), ("DONE", True))
        self.cleared()
        self.assertEqual(self.rec()["nodes"]["A"]["usd"], 2.0)

    def test_a_skipped_node(self):
        self.broken(node("A"), node("C"), max_usd=100)
        self.tick()
        self.run_main("skip", "camp-1", "A", "--stop")
        self.assertEqual(self.st("A"), "SKIPPED")
        self.cleared()

    def test_a_node_whose_fleet_record_is_gone(self):
        self.broken(node("A"), node("C"), max_usd=100)
        self.fleet_set("A", status="DONE")
        self.tick()
        self.fleet_drop("A")
        self.tick()
        self.cleared()

    def test_a_key_that_another_worker_has_now_leaves_the_cost_as_read_last(self):
        self.broken(node("A"), node("C"), max_usd=100)
        self.fleet_set("A", status="DONE")
        self.tick()
        self.fleet_set("A", created=self.clock + 500, status="RUNNING")
        self.tick()
        rec = self.rec()
        self.assertEqual((rec["nodes"]["A"].get("usd_unknown"), rec["nodes"]["A"]["usd"]), (None, 1.5))

    def test_a_retry_reads_the_last_cost_and_forgets_the_old_record(self):
        for closed in (True, False):  # a fresh start at once, and one after fleet refused the resume
            with self.subTest(closed=closed):
                cid = "camp-closed" if closed else "camp-refused"
                key = "K" if closed else "L"
                self.campaign(self.plan([node(key)], cid=cid), max_usd=100)
                state_seed.seed_record("usd", key, {"sessions": {"s1": 1.5}})
                self.tick(cid)
                self.tick(cid)
                state_seed.break_record("usd", key)
                self.fleet_set(key, status="ABORTED", pr_status=[])
                self.tick(cid)
                self.assertIn("usd_unknown", self.rec(cid)["nodes"][key])
                if closed:
                    tc.update(cid, lambda r: r["nodes"][key].update(
                        prs=[{"url": "https://example.test/pull/1", "state": "CLOSED", "ci": "?"}]))
                else:
                    self.fleet_conf(resume_fails={key: "no"})
                self.run_main("retry", cid, key, "--now")
                n = self.rec(cid)["nodes"][key]
                self.assertEqual((n["status"], n["usd_prior"], n.get("usd_unknown")), ("READY", 1.5, None))
                self.assertIsNone(tempo_state.record("usd", key))

    def test_the_hold_of_an_unknown_cost_is_never_overridden(self):
        self.campaign(self.plan([node("A"), node("C", lane="S")], [edge("A", "C")]), max_usd=100, hold_max_minutes=1)
        state_seed.seed_record("usd", "A", {"sessions": {"s1": 1.5}})
        self.tick()
        self.tick()
        state_seed.break_record("usd", "A")
        self.fleet_set("A", status="DONE")
        self.tick()
        self.assertIn("cost unknown", self.rec()["hold"] or "")
        self.at(self.clock + 7200)
        self.tick()
        self.assertEqual(self.started(), ["A"])


class OneSupervisor(Base):
    """One supervisor per campaign."""

    def setUp(self):
        super().setUp()
        os.environ["TEMPO_CAMPAIGN_HANDSHAKE"] = "30"

    def supervisors(self):
        out = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True,
                             errors="replace").stdout
        mine = str(SCRIPTS / "tempo_campaign.py")
        return [int(x.split()[0]) for x in out.splitlines() if x.rstrip().endswith(f"{mine} _supervise {self.cid}")]

    def until(self, check, timeout=30):
        end = time.time() + timeout
        while time.time() < end and not check():
            time.sleep(0.1)
        self.assertTrue(check())

    def campaign_of_its_own(self):
        self.cid = f"one-{os.getpid()}-{self._testMethodName[-6:].strip('_').replace('_', '-')}"
        self.campaign(self.plan([node("A")], cid=self.cid))
        self.addCleanup(lambda: [os.kill(p, signal.SIGKILL) for p in self.supervisors()])

    def test_two_spawns_at_once_leave_one_and_both_are_answered(self):
        self.campaign_of_its_own()
        got = []

        def spawn():
            try:
                got.append(REAL_SPAWN(self.cid))
            except RuntimeError as e:
                got.append(e)
        threads = [threading.Thread(target=spawn) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertTrue(all(isinstance(x, int) for x in got), got)
        self.until(lambda: len(self.supervisors()) == 1)
        self.assertEqual(self.supervisors(), [self.rec(self.cid)["supervisor_pid"]])

    def test_a_spawn_beside_a_living_one_is_answered_with_it(self):
        self.campaign_of_its_own()
        first = REAL_SPAWN(self.cid)
        self.assertEqual(REAL_SPAWN(self.cid), first)
        self.until(lambda: self.supervisors() == [first])

    def test_a_second_one_claims_nothing_and_a_displaced_one_writes_and_calls_nothing(self):
        self.campaign(self.plan([node("A")]))
        other = subprocess.Popen([PY, "-c", "import time; time.sleep(60)", "_supervise", "camp-1"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        tc.update("camp-1", lambda r: r.update(supervisor_pid=other.pid))
        self.assertIsNone(tc.claim_supervisor("camp-1"))
        with mock.patch.object(tc, "OWNER", {"cid": "camp-1", "pid": os.getpid(), "start": None}):
            with self.assertRaises(tc.Deposed):
                tc.update("camp-1", lambda r: r.update(reason="mine"))
            with self.assertRaises(tc.Deposed):
                tc.fleet("pause", "A")
        self.assertEqual((self.rec()["reason"], self.calls("pause")), ("", []))

    def test_a_supervisor_that_is_gone_is_replaced_whatever_has_its_pid(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r.update(supervisor_pid=os.getppid(), supervisor_start="another"))
        mine = tc.claim_supervisor("camp-1")
        self.assertEqual((mine["pid"], self.rec()["supervisor_pid"]), (os.getpid(), os.getpid()))

    def test_a_pid_that_cannot_be_judged_is_not_killed_and_counts_as_alive(self):
        self.campaign(self.plan([node("A")]))
        rec = {**self.rec(), "supervisor_pid": os.getppid()}
        with mock.patch.object(tc, "sup_judged", lambda rec: None), \
                mock.patch.object(tempo_os, "kill", side_effect=AssertionError("killed")):
            self.assertTrue(tc.sup_alive(rec))
            tc.kill_supervisor(rec)


class Unreadable(Base):
    """What a command does beside a campaign that cannot be read."""

    def two(self, state="RUNNING"):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r.update(state=state))
        self.campaign(self.plan([node("B")], cid="camp-2"))
        state_seed.break_record("campaign", "camp-2")

    def test_a_start_is_refused_while_a_campaign_cannot_be_read(self):
        self.two(state="DONE")
        out = self.run_main("start", self.write_plan(self.plan([node("B")], cid="camp-3")), code=1)
        self.assertIn("camp-2 UNREADABLE", out)
        self.assertIsNone(tc.load("camp-3"))

    def test_an_ended_one_blocks_nothing_and_stop_ends_a_live_one(self):
        self.two(state="DONE")
        self.campaign(self.plan([node("E")], cid="camp-4"))
        tc.update("camp-4", lambda r: r.update(state="DONE"))
        state_seed.break_record("campaign", "camp-4")
        out = self.run_main("start", self.write_plan(self.plan([node("C")], cid="camp-3")), code=1)
        self.assertNotIn("camp-4", out)  # it is over
        self.assertIn("stop camp-2", out)
        self.assertNotIn("db export", out)
        self.assertIn("workers in the fleet are untouched", self.run_main("stop", "camp-2"))
        self.run_main("start", self.write_plan(self.plan([node("C")], cid="camp-3")))
        self.assertEqual(tc.load("camp-3")["state"], "RUNNING")

    def test_the_supervisor_of_a_stopped_one_ends(self):
        self.two()
        self.run_main("stop", "camp-2")
        with mock.patch.object(tc, "sleep", side_effect=AssertionError("it waits on")):
            self.assertEqual(tc.supervise("camp-2"), 0)
            self.assertEqual(tc._supervise("camp-2", "an owner"), 0)

    def test_so_is_the_resume_of_a_stopped_one(self):
        self.two(state="STOPPED")
        self.assertIn("camp-2 UNREADABLE", self.run_main("resume", "camp-1", code=1))
        self.assertEqual(self.rec()["state"], "STOPPED")

    def test_the_body_lists_it(self):
        self.two()
        bad = []
        body = tc.status_body(unreadable=bad)
        self.assertEqual([(c["id"], c["state"]) for c in body["campaigns"]],
                         [("camp-1", "RUNNING"), ("camp-2", "UNREADABLE")])
        self.assertEqual(body["campaigns"][1]["unreadable"], str(bad[0][1]))
        self.assertEqual(body["campaigns"][1]["reason"], str(bad[0][1]))
        out = self.run_main("status")
        self.assertEqual(out.count("camp-2 UNREADABLE"), 1, out)

    def test_a_stored_record_is_not_said_to_be_a_file(self):
        self.two()
        out = self.run_main("status", "camp-2")
        self.assertNotIn("repair the file", out)
        self.assertRegex(out, r"the stored record is damaged: `.* stop camp-2`")

    def test_a_passed_reset_is_not_slept_on_while_the_readings_cannot_be_read(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r.update(state="LIMIT", limit={
            "window": "five_hour", "resets_at": self.clock - 100, "reason": "x", "since": 1, "source": "usage"}))
        with mock.patch.object(tc.tempo_usage, "readings", side_effect=tempo_state.StoreError("busy")), \
                mock.patch.object(tc, "poll_seconds", lambda rec: 30.0):  # longer than the 1 s of the fault
            self.assertEqual(self.tick(), 30.0)

    def test_no_git_runs_inside_the_write_that_takes_a_node(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="READY"))
        tempo_procs._REPO_IDS.clear()
        real, inside = tempo_state.change_record, []

        def change(kind, key, fn):
            def edit(rec):
                before = set(tempo_procs._REPO_IDS)
                out = fn(rec)
                inside.extend(set(tempo_procs._REPO_IDS) - before)
                return out
            return real(kind, key, edit)
        with mock.patch.object(tempo_state, "change_record", change):
            self.assertTrue(tc.start_node("camp-1", "A", fl=[{"key": "other", "status": "RUNNING",
                                                              "repo": str(self.tmp)}]))
        self.assertEqual(inside, [])


class Guards(Base):
    def broken_beside(self):
        self.campaign(self.plan([node("A")]))
        self.campaign(self.plan([node("B")], cid="camp-2"))
        state_seed.break_record("campaign", "camp-2")

    def test_a_start_cut_off_is_not_started_again_while_its_record_cannot_be_read(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="STARTING", started_at=self.clock))
        with self.fleet_locked() as s:
            s["records"]["A"] = {"key": "A", "status": "UNREADABLE", "unreadable": "bad text"}
        self.at(self.clock + 600)
        self.tick()
        self.assertEqual((self.st("A"), self.started()), ("STARTING", []))

    def test_an_unreadable_campaign_keeps_a_watcher_up_and_is_said_again_after_it_was_read(self):
        self.broken_beside()
        tc.update("camp-1", lambda r: r.update(state="DONE", ended=1.0))
        mem = {}
        lines, live = tc.watch_step(mem, self.clock)
        self.assertEqual((len(lines), live), (1, True))
        self.assertEqual(tc.watch_step(mem, self.clock, only="camp-1"), ([], False))
        state_seed.drop_record("campaign", "camp-2")
        self.campaign(self.plan([node("B")], cid="camp-2"))
        mem = {}
        tc.watch_step(mem, self.clock)
        mem["camp-2"]["unread"] = True  # it was said, and the record is read again now
        tc.watch_step(mem, self.clock)
        self.assertNotIn("unread", mem["camp-2"])

    def test_the_watcher_goes_on_when_its_memory_cannot_be_read(self):
        self.campaign(self.plan([node("A")]))
        real, raised = tc.watch_file, []

        def watch_file(cid=None):
            if not raised:
                raised.append(1)
                raise tempo_state.StoreError("busy")
            return real(cid)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tc, "watch_file", watch_file), mock.patch.object(tc, "sleep", self.pass_time), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(tc.watch(max_s=3), 0)
        self.assertIn("busy", err.getvalue())
        self.assertIn("the watcher ends after 3 s", out.getvalue())

    def test_the_watcher_goes_on_when_its_lease_is_not_released(self):
        self.campaign(self.plan([node("A")]))
        real, deletes = tempo_state._delete, []

        def delete(db, table, where):
            if table == "leases":
                deletes.append(1)
                if len(deletes) == 2:
                    raise tempo_state.StoreError("busy")
            return real(db, table, where)
        done = []

        def run():
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                done.append(tc.watch(max_s=3))
        with mock.patch.object(tempo_state, "_delete", delete), mock.patch.object(tc, "sleep", self.pass_time):
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            thread.join(30)
        self.assertEqual(done, [0])
        self.assertIsNone(tempo_state.leased("campaign-watch:all"))

    def test_repair_names_one_it_cannot_read(self):
        self.broken_beside()
        self.assertIn("camp-2 UNREADABLE", self.run_main("repair"))

    def test_the_resume_of_a_campaign_holds_its_stop_lease(self):
        self.campaign(self.plan([node("A")]))
        held = []
        with mock.patch.object(tc, "resume_campaign",
                               lambda a: held.append(tempo_state.leased("campaign-stop:camp-1")) or 0):
            self.run_main("resume", "camp-1")
        self.assertEqual(held[0]["pid"], os.getpid())

    def test_the_summary_has_a_second_place_that_need_not_be_there(self):
        self.campaign(self.plan([node("A")]))
        rec = self.rec()
        rec["plan_path"] = str(self.tmp / "gone" / "plan.json")
        shutil.rmtree(tc.rec_dir("camp-1"), ignore_errors=True)
        self.assertEqual(tc.write_summary(rec), tc.rec_dir("camp-1") / "summary.md")


class EndOfSupervision(Base):
    def test_a_campaign_that_ends_logs_that_its_supervisor_is_done(self):
        self.campaign(self.plan([node("A")]))
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="SKIPPED"))
        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        with mock.patch.object(tc, "sleep", lambda s: None):
            self.assertEqual(tc.supervise("camp-1"), 0)
        text = tc.log_path("camp-1").read_text()
        self.assertIn("supervisor done", text)
        self.assertNotIn("names another", text)
        self.assertIsNone(self.rec()["supervisor_pid"])


class UnreadableFleetRecord(Base):
    """`status --json` lists a fleet record that cannot be read as its key, UNREADABLE and why."""

    def unreadable(self, key):
        with self.fleet_locked() as s:
            s["records"][key] = {"key": key, "status": "UNREADABLE", "unreadable": "bad text"}

    def test_its_slot_counts_as_taken(self):
        self.cap = 3
        self.unreadable("other")
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S"), node("C", lane="S")]))
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        self.assertIn("3 of 3 busy", self.rec()["nodes"]["C"]["reason"])

    def test_the_nodes_own_one_is_not_taken_as_gone(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.tick()
        self.unreadable("A")
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")
        self.assertIn("A is RUNNING", self.run_main("skip", "camp-1", "A", code=1))
        self.assertIn("fleet could not be read", self.run_main("skip", "camp-1", "A", "--stop", code=1))


class QueuedResume(Base):
    """#254: `resume` or `answer` of a node with no slot waits for admission when there is no room."""

    def full(self, *extra, status="ABORTED", cap=2, **settings):
        """A ended (holding nothing), B and C fill the cap."""
        self.cap = cap
        settings.setdefault("max_weight", 10)
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"], *extra), retries=0, **settings)
        self.tick()
        self.fleet_set("A", status=status, reason="boom")
        self.tick()
        self.tick()
        self.assertEqual([self.st(x) for x in "BC"], ["RUNNING", "RUNNING"])

    def queue(self, *words):
        return self.run_main("resume", "camp-1", "A", "--", *(words or ("go", "on")))

    def a(self):
        return self.rec()["nodes"]["A"]

    def sent(self):
        return [c for c in self.calls("resume") + self.calls("answer") if c[1] == "A"]

    def free(self):
        self.fleet_set("B", status="DONE")
        self.tick()

    def body_a(self):
        return next(x for c in tc.status_body()["campaigns"] for w in c["waves"] for x in w if x["id"] == "A")

    def test_a_resume_with_no_room_is_queued_and_sent_once(self):
        self.full()
        out = self.queue()
        self.assertIn("NODE: camp-1/A ABORTED queued: your resume is sent when admission lets it "
                      "(waits for a fleet slot (2 of 2 busy), repo limit: ", out)
        self.assertIn("your resume waits for admission (waits for a fleet slot", self.body_a()["reason"])
        self.tick()
        self.assertEqual(self.sent(), [])
        self.free()
        for _ in range(3):
            self.tick()
        self.assertEqual(self.sent(), [["resume", "A", "--", "go on"]])
        self.assertIsNone(self.a()["queued_resume"])
        self.assertEqual(self.st("A"), "RUNNING")

    def test_a_second_resume_replaces_the_queued_one(self):
        self.full()
        self.queue("first")
        self.queue("second")
        self.free()
        self.assertEqual(self.sent(), [["resume", "A", "--", "second"]])

    def test_a_paused_campaign_says_so_and_sends_after_its_resume(self):
        self.full()
        self.run_main("pause", "camp-1")
        self.assertIn("the campaign is PAUSED (paused by you)", self.queue())
        self.free()
        self.assertEqual(self.sent(), [])
        self.run_main("resume", "camp-1")
        self.tick()
        self.assertEqual(len(self.sent()), 1)

    def test_an_answer_at_gate_pr_or_a_merge_wait_is_queued_at_a_full_fleet(self):
        for wait, verb in (("gate-pr", "answer"), ("merge", "resume")):
            with self.subTest(wait):
                self.save_fleet({"records": {}})
                self.state_file.with_name(self.state_file.name + ".calls").unlink(missing_ok=True)
                self.cap = 2
                self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), max_weight=10)
                self.tick()
                self.wait_as("A", wait)
                self.tick()
                self.tick()
                self.assertEqual(self.st("C"), "RUNNING")
                self.assertIn("queued", self.run_main(verb, "camp-1", "A", "--", "yes"))
                self.tick()
                self.assertEqual(self.sent(), [])
                self.free()
                self.assertEqual(self.sent(), [[verb, "A", "--", "yes"]])

    def test_an_answer_over_the_weight_cap_is_queued(self):
        self.cap = 5
        self.campaign(self.plan([node(x) for x in "ABC"]), max_weight=4)
        self.tick()
        self.wait_as("A", "gate-pr")
        self.tick()
        self.tick()
        self.assertIn("waits for weight (w4+2 over 4)", self.run_main("answer", "camp-1", "A", "--", "yes"))
        self.free()
        self.assertEqual(len(self.sent()), 1)

    def test_an_answer_to_a_worker_that_waits_on_nothing_goes_to_fleet_at_once(self):
        self.full()
        self.run_main("answer", "camp-1", "A", "--", "yes")
        self.assertEqual(self.sent(), [["answer", "A", "--", "yes"]])

    def test_an_answer_to_a_waiting_node_at_a_full_fleet_is_sent_at_once(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]))
        self.tick()
        self.ask("A")
        self.tick()
        out = self.run_main("answer", "camp-1", "A", "--", "go", "on")
        self.assertIn("A  RUNNING", out)
        self.assertIn("SENT: A", out)
        self.assertIsNone(self.a()["queued_resume"])

    def test_a_queued_resume_of_a_skipped_node_is_dropped(self):
        self.full()
        self.queue()
        self.run_main("skip", "camp-1", "A")
        self.free()
        self.assertEqual((self.st("A"), self.sent()), ("SKIPPED", []))

    def test_a_stopped_campaign_drops_the_queued_resume(self):
        self.full()
        self.queue()
        self.run_main("stop", "camp-1")
        self.assertIsNone(self.a()["queued_resume"])
        self.assertEqual(self.sent(), [])

    def test_a_worker_resumed_by_hand_drops_the_queued_resume(self):
        self.full()
        self.queue()
        self.fleet_set("A", status="RUNNING")
        self.tick()
        self.assertIsNone(self.a()["queued_resume"])
        self.assertEqual(self.body_a()["reason"], "queued resume dropped: the worker moved")
        self.free()
        self.assertEqual(self.sent(), [])
        self.fleet_set("A", status="DONE")
        self.tick()
        self.assertIsNone(self.a()["resume_note"])

    def test_a_worker_that_moves_before_the_send_drops_the_queued_resume_with_its_note(self):
        self.full()
        self.queue()
        real, moved = tc.own_fleet, []

        def own_fleet(n, key):  # after the tick's fleet list, before the send
            if not moved:
                moved.append(1)
                self.fleet_set("A", status="DONE")
            return real(n, key)
        with mock.patch.object(tc, "own_fleet", own_fleet):
            self.free()
        self.assertEqual((moved, self.sent()), ([1], []))
        self.tick()
        self.assertIsNone(self.a()["queued_resume"])
        self.assertEqual(self.body_a()["reason"], "queued resume dropped: the worker moved")
        self.tick()
        self.assertEqual((self.body_a()["reason"], self.sent()), ("queued resume dropped: the worker moved", []))

    def test_a_refused_queued_resume_quotes_fleet_and_is_not_sent_again(self):
        self.full()
        self.queue()
        self.fleet_conf(resume_fails=True)
        self.free()
        for _ in range(3):
            self.tick()
        self.assertEqual(len(self.sent()), 1)
        self.assertIsNone(self.a()["queued_resume"])
        self.assertIn("cannot be resumed", self.body_a()["reason"])

    def test_a_refused_direct_resume_clears_its_claim(self):
        self.campaign(self.plan([node("A")]), retries=0)
        self.tick()
        self.fleet_set("A", status="ABORTED")
        self.tick()
        self.fleet_conf(resume_fails=True)
        self.assertIn("cannot be resumed", self.run_main("resume", "camp-1", "A", code=1))
        self.assertIsNone(self.a()["queued_resume"])

    def crash(self, code):
        real = tc.fleet

        def fleet(*args, **kw):
            if args[0] == "resume":
                return subprocess.CompletedProcess(args, code, "", "timed out")
            return real(*args, **kw)
        return mock.patch.object(tc, "fleet", fleet)

    def test_a_fleet_call_that_timed_out_is_sent_again_only_after_the_claim_lapses(self):
        self.full()
        self.queue()
        t0 = self.clock
        with self.crash(127):
            self.free()
        self.assertEqual(self.a()["queued_resume"]["sent_at"], t0)
        self.at(t0 + 60)
        self.tick()
        self.assertEqual(self.sent(), [])
        self.at(t0 + tc.START_LOST_S + 1)
        self.tick()
        self.tick()
        self.assertEqual(self.sent(), [["resume", "A", "--", "go on"]])

    def test_a_claim_in_flight_refuses_another_command_skip_and_retry_and_stop_waits(self):
        self.full()
        self.fleet_set("B", status="DONE")
        self.tick()
        with self.crash(127):
            self.run_main("resume", "camp-1", "A", "--", "go", code=1)
        for args in (("resume", "camp-1", "A"), ("skip", "camp-1", "A"), ("retry", "camp-1", "A")):
            with self.subTest(args[0]):
                self.assertIn("being resumed now", self.run_main(*args, code=1))
        self.assertIn("being resumed by the fleet now", self.run_main("stop", "camp-1", code=1))
        self.at(self.clock + tc.START_LOST_S + 1)
        self.run_main("stop", "camp-1")

    def test_a_retry_clears_the_queued_resume(self):
        self.full()
        self.queue()
        self.run_main("retry", "camp-1", "A")
        self.assertIsNone(self.a()["queued_resume"])
        self.free()
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("after it failed", self.sent()[0][-1])

    def test_a_queued_resume_keeps_the_campaign_open_and_needs_nothing_from_you(self):
        self.cap = 1
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")]), retries=0)
        self.tick()
        self.fleet_set("A", status="ABORTED")
        self.tick()
        self.queue()
        self.fleet_set("B", status="DONE")
        self.fleet_set("OTHER", status="RUNNING")
        self.tick()
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual(tc.status_body()["campaigns"][0]["needs_you"], [])

    def test_a_queued_resume_of_a_done_plan_node_is_sent_once(self):
        self.cap = 1
        self.campaign(self.plan([node("A", lane="S", flow="plan"), node("B", lane="S")]))
        self.tick()
        self.fleet_set("A", status="WAITING", task_state={"status": "WAITING-ON-JORGE", "stage": "PLANNED"})
        self.tick()
        self.tick()
        self.assertEqual((self.st("A"), self.st("B")), ("DONE", "RUNNING"))
        self.queue("build")
        self.free()
        self.at(self.clock + tc.START_LOST_S + 1)
        self.tick()
        self.assertEqual(len(self.sent()), 1)
        self.assertIsNone(self.a()["queued_resume"])

    def planned_and_running(self, **settings):
        """Plan node A is DONE and its worker runs a build you started: a resume leaves its status, so its moves."""
        self.cap = 3
        self.campaign(self.plan([node("A", lane="S", flow="plan"), node("B", lane="S")]), **settings)
        self.tick()
        self.fleet_set("A", status="WAITING", task_state={"status": "WAITING-ON-JORGE", "stage": "PLANNED"})
        self.tick()
        self.tick()
        self.assertEqual((self.st("A"), self.st("B")), ("DONE", "RUNNING"))
        self.fleet_set("A", status="RUNNING", task_state={"status": "RUNNING", "stage": "BUILD"})
        self.tick()

    def assert_sent_once_and_settled(self):
        self.assertIsNone(self.a()["queued_resume"])
        for _ in range(3):
            self.at(self.clock + tc.START_LOST_S + 1)
            self.tick()
        self.assertEqual(self.sent(), [["resume", "A", "--", "also X"]])
        self.fleet_set("B", status="DONE")
        self.tick()
        self.assertEqual(self.rec()["state"], "DONE")

    def test_words_to_a_worker_that_already_runs_are_sent_once(self):
        self.planned_and_running()
        self.assertIn("SENT: A", self.queue("also X"))
        self.assert_sent_once_and_settled()

    def test_queued_words_to_a_worker_that_already_runs_are_sent_once(self):
        self.planned_and_running(max_weight=1)
        self.assertIn("queued", self.queue("also X"))
        self.fleet_set("B", status="CI-WAIT")  # holds no weight: there is room now
        self.tick()
        self.assert_sent_once_and_settled()

    def test_a_resume_of_a_worker_that_ended_since_the_last_poll_waits_for_room(self):
        self.full()
        self.fleet_set("B", status="ABORTED", reason="boom")  # not polled yet: B is stored RUNNING
        self.assertIn("SENT: A", self.queue())
        out = self.run_main("resume", "camp-1", "B", "--", "go")
        self.assertIn("NODE: camp-1/B ABORTED queued:", out)
        self.assertEqual([c[1] for c in self.calls("resume")], ["A"])

    def test_an_answer_to_a_running_worker_that_holds_no_slot_waits_for_room(self):
        self.full()
        self.fleet_set("A", status="RUNNING", shown="ORPHANED", terminal="t-A", worker_alive=False)
        self.tick()
        self.assertIn("queued", self.run_main("answer", "camp-1", "A", "--", "yes"))
        self.assertEqual(self.sent(), [])

    def test_stop_stops_the_worker_of_a_lapsed_claim(self):
        self.full()
        self.queue()
        real = tc.fleet

        def late(*args, **kw):  # the resume arrives, but the call times out
            r = real(*args, **kw)
            return subprocess.CompletedProcess(args, 127, "", "timed out") if args[0] == "resume" else r
        with mock.patch.object(tc, "fleet", late):
            self.free()
        self.at(self.clock + tc.START_LOST_S + 1)  # no tick ran since
        self.run_main("stop", "camp-1")
        self.assertIn(["stop", "A"], self.calls("stop"))
        self.assertIsNone(self.a()["queued_resume"])

    def late(self):
        """A `fleet resume` that arrives, but whose call times out."""
        real = tc.fleet

        def fleet(*args, **kw):
            r = real(*args, **kw)
            return subprocess.CompletedProcess(args, 127, "", "timed out") if args[0] == "resume" else r
        return mock.patch.object(tc, "fleet", fleet)

    def lapsed(self, fake):
        self.full()
        self.queue()
        with fake:
            self.free()
        self.at(self.clock + tc.START_LOST_S + 1)  # no tick ran since

    def skip_lapsed(self, fake, arrived):
        self.lapsed(fake)
        before = self.a()["queued_resume"]
        out = self.run_main("skip", "camp-1", "A", code=1)
        self.assertIn("A: your resume may have reached its worker; skip it with --stop", out)
        self.assertEqual((self.st("A"), self.a()["queued_resume"]), ("ABORTED", before))
        out = self.run_main("skip", "camp-1", "A", "--stop")
        self.assertEqual(["stop", "A"] in self.calls("stop"), arrived, out)
        self.assertEqual((self.st("A"), self.a()["queued_resume"]), ("SKIPPED", None))
        return out

    def test_skip_of_a_lapsed_claim_needs_stop_and_stops_its_worker(self):
        self.skip_lapsed(self.late(), True)

    def test_skip_of_a_lapsed_claim_that_never_arrived_stops_nothing(self):
        self.assertIn("already ABORTED", self.skip_lapsed(self.crash(127), False))

    def test_replan_that_removes_a_node_with_a_lapsed_claim_needs_stop(self):
        self.lapsed(self.late())
        new = self.write_plan(self.plan([node("B", lane="S"), node("C", lane="S")]), "next.json")
        out = self.run_main("replan", "camp-1", new, code=1)
        self.assertIn("A is live; replan with --stop", out)
        self.assertIn("A", self.rec()["nodes"])
        self.run_main("replan", "camp-1", new, "--stop")
        self.assertIn(["stop", "A"], self.calls("stop"))
        self.assertNotIn("A", self.rec()["nodes"])

    def two_of(self, cap=2, keys="ABC"):
        self.cap = cap
        self.campaign(self.plan([node(x, lane="S") for x in keys]), retries=0, max_weight=10)
        self.tick()
        self.tick()

    def test_a_wait_that_became_a_question_since_the_last_poll_keeps_its_slot(self):
        self.full()
        self.wait_as("B", "gate-pr")
        self.tick()
        self.assertIn("SENT: B", self.run_main("answer", "camp-1", "B", "--", "new", "title"))
        self.ask("B")  # no tick: B is stored at GATE-PR
        self.assertIn("queued", self.queue())
        self.tick()
        self.assertIn("SENT: B", self.run_main("answer", "camp-1", "B", "--", "yes"))
        self.assertEqual(self.sent(), [])

    def test_a_wait_whose_read_failed_counts_as_a_question(self):
        self.two_of(keys="ABCD")
        self.wait_as("B", "gate-pr")
        self.tick()  # C takes the slot
        self.fleet_set("B", status="RUNNING")
        self.ask("B")
        self.fleet_set("A", status="DONE")
        with mock.patch.object(tc, "fleet_one", lambda key: None):
            self.tick()
        r = self.rec()
        self.assertEqual((r["nodes"]["B"]["wait_kind"], tc.holds(r, r["nodes"]["B"])), (None, True))
        self.assertEqual(self.started(), ["A", "B", "C"])

    def test_a_read_of_an_earlier_move_never_sets_the_kind_of_wait(self):
        self.full()
        self.wait_as("B", "gate-pr")
        self.tick()
        self.at(self.clock + 200)  # its PRs are read again

        def moved():
            self.fleet_set("B", status="RUNNING")
            self.ask("B")
            self.queue()
        with self.inside(("status", "B", "--json"), moved, after=True):
            self.tick()
        self.assertNotEqual(self.rec()["nodes"]["B"]["wait_kind"], "gate-pr")

    def ending(self, command):
        """The next tick ends the campaign, and `command` runs just before it writes that."""
        self.cap = 1
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")]), retries=0)
        self.tick()
        self.fleet_set("A", status="ABORTED", reason="boom")
        self.tick()
        self.fleet_set("B", status="DONE")
        self.fleet_set("OTHER", status="RUNNING")
        with self.before_write("end", command):
            return self.tick()

    def test_a_resume_queued_as_the_campaign_ends_is_sent(self):
        wait = self.ending(lambda: self.run_main("resume", "camp-1", "A", "--", "go"))
        self.assertIsNotNone(wait)
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.fleet_set("OTHER", status="DONE")
        self.tick()
        self.assertEqual(self.sent(), [["resume", "A", "--", "go"]])

    def test_a_command_right_after_the_end_starts_a_new_supervisor(self):
        self.cap = 1
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")]), retries=0)
        with mock.patch.object(tc, "sup_alive", lambda rec: bool(rec.get("supervisor_pid"))):
            tc.update("camp-1", lambda r: r.update(supervisor_pid=4242))
            self.tick()
            self.fleet_set("A", status="ABORTED", reason="boom")
            self.tick()
            self.fleet_set("B", status="DONE")
            self.assertIsNone(self.tick())
            with mock.patch.object(tc, "spawn_supervisor") as spawn:
                self.run_main("resume", "camp-1", "A", "--", "go")
        self.assertEqual(spawn.call_count, 1)

    def test_a_bare_resume_of_a_node_that_finished_since_the_last_poll_is_refused(self):
        for cap in (3, 2):
            with self.subTest(cap=cap):
                self.save_fleet({"records": {}})
                self.cap = cap
                self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), retries=0, max_weight=10)
                self.tick()
                self.wait_as("A", "merge")
                self.tick()
                self.tick()
                self.fleet_set("A", status="DONE")
                self.assertIn("A is DONE: nothing to resume", self.run_main("resume", "camp-1", "A", code=1))
                self.assertEqual(self.calls("resume"), [])

    def test_a_claim_keeps_its_room_until_its_call_returned(self):
        self.two_of()

        def ends():
            self.fleet_set("A", status="ABORTED", reason="boom")
            self.tick()
        with self.inside(("resume", "A"), ends):
            self.run_main("resume", "camp-1", "A", "--", "w")
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        self.assertEqual(self.st("A"), "RUNNING")

    def test_an_answer_fleet_refuses_leaves_the_queued_resume(self):
        self.full()
        self.queue()
        real = tc.fleet

        def refusing(*args, **kw):
            if args[0] == "answer":
                return subprocess.CompletedProcess(args, 1, "", "not waiting")
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", refusing):
            self.run_main("answer", "camp-1", "A", "--", "yes", code=1)
        self.free()
        self.assertEqual(self.sent(), [["resume", "A", "--", "go on"]])

    def test_a_refused_command_that_replaced_a_queued_one_leaves_a_note(self):
        self.full()
        self.queue()
        self.fleet_set("B", status="DONE")  # room, and no tick
        self.fleet_conf(resume_fails=True)
        self.run_main("resume", "camp-1", "A", "--", "second", code=1)
        self.assertEqual(self.body_a()["reason"],
                         "queued resume dropped: a second command replaced it, and that one did not get through")

    def test_a_timed_out_command_that_replaced_a_queued_one_leaves_a_note(self):
        self.full()
        self.queue()
        self.fleet_set("B", status="DONE")  # room, and no tick
        with self.crash(127):
            self.run_main("resume", "camp-1", "A", code=1)
        self.assertEqual(self.body_a()["reason"],
                         "queued resume dropped: a second command replaced it, and that one did not get through")

    def test_resume_with_a_config_that_is_not_valid_yaml_names_the_problem(self):
        plan = self.plan([node("A")])
        self.campaign(plan)
        self.run_main("pause", "camp-1")
        before = self.rec()
        config = self.repo / ".tempo" / "config.yaml"
        config.write_text("limits: [max_parallel_tasks: 9\n  bad: {yaml\n")
        with mock.patch.object(tc, "resolve_config", REAL_RESOLVE):
            for args, code in ((("resume", "camp-1"), 1), (("check", self.write_plan(plan, "next.json")), 0)):
                with self.subTest(args[0]):
                    out = self.run_main(*args, code=code)
                    for part in (str(config), "not valid YAML", "line 2, column 6"):
                        self.assertIn(part, out)
        self.assertEqual(self.rec(), before)

    def test_stop_during_a_resume_of_a_waiting_node_warns_and_a_second_stop_ends_it(self):
        self.full()
        self.wait_as("B", "gate-pr")
        self.tick()
        with self.inside(("resume", "B"), lambda: self.run_main("stop", "camp-1", code=1)):
            self.run_main("resume", "camp-1", "B", "--", "go")
        self.run_main("stop", "camp-1")
        self.assertEqual(self.fleet_state()["records"]["B"]["status"], "ABORTED")

    def test_skip_stop_never_skips_a_worker_resumed_since_its_stop(self):
        self.full()

        def resumed():
            self.run_main("resume", "camp-1", "B", "--", "go")
            self.tick()
        with self.inside(("stop", "B"), resumed, after=True):
            out = self.run_main("skip", "camp-1", "B", "--stop", code=1)
        self.assertIn("B may run again since its stop", out)
        self.assertNotEqual(self.st("B"), "SKIPPED")

    def test_a_fleet_list_read_earlier_never_undoes_a_later_read(self):
        self.full()
        old = tc.fleet_records()
        self.ask("B")
        self.queue()  # a command reads the fleet and stores B's question
        self.assertEqual(self.st("B"), "WAITING")
        tc.update("camp-1", lambda r: tc.sync(r, {x["key"]: x for x in old}, self.clock))
        self.assertEqual(self.st("B"), "WAITING")

    def test_a_question_not_polled_yet_keeps_its_slot(self):
        self.full()
        self.ask("B")  # no tick
        self.assertIn("queued", self.queue())
        self.tick()
        self.assertIn("SENT: B", self.run_main("answer", "camp-1", "B", "--", "yes"))
        self.assertEqual(self.sent(), [])

    def stall(self, key, reset_in=5):
        self.fleet_set(key, status="STALLED", reason="usage limit: gave up", limit_reset_at=self.clock + reset_in)

    def test_an_answer_to_a_question_not_polled_yet_is_sent_at_once_after_a_lowered_cap(self):
        self.two_of(keys="AB")
        t0 = self.clock
        self.stall("A")
        self.tick()
        tc.update("camp-1", lambda r: r.update(cap=1))
        self.ask("B")
        self.assertIn("SENT: B", self.run_main("answer", "camp-1", "B", "--", "yes"))
        self.at(t0 + 10)
        self.tick()
        self.tick()
        self.assertEqual(self.calls("resume"), [])
        self.fleet_set("B", status="DONE")
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])

    def write_entry(self, key, verb, words):
        def go(r):
            n = r["nodes"][key]
            n["queued_resume"] = {"verb": verb, "words": words, "moves": n["fleet_moves"], "sent_at": None,
                                  "why": None}
        tc.update("camp-1", go)

    def test_a_queued_command_for_a_node_that_keeps_its_room_is_always_sent(self):
        self.two_of(keys="AB")
        t0 = self.clock
        self.stall("A")
        self.ask("B")
        self.tick()
        tc.update("camp-1", lambda r: r.update(cap=1))
        self.write_entry("B", "answer", "go")
        self.set_machine(free_pct=1)
        self.at(t0 + 10)
        self.tick()
        self.tick()
        self.assertEqual(self.calls("answer"), [["answer", "B", "--", "go"]])
        self.assertEqual(self.calls("resume"), [])

    def test_an_answer_to_a_gate_pr_not_polled_yet_waits_for_room(self):
        self.two_of(keys="AB")
        self.wait_as("B", "gate-pr")
        self.fleet_set("OTHER", status="RUNNING")
        self.assertIn("queued", self.run_main("answer", "camp-1", "B", "--", "yes"))
        self.assertEqual(self.calls("answer"), [])

    def test_a_refused_resume_is_not_sent_again_after_admission_wrote_why(self):
        self.full()
        self.queue("first")
        self.fleet_conf(resume_fails=True)
        fleet, machine = tc.fleet, tc.machine
        claimed, noted, threads, got = threading.Event(), threading.Event(), [], []

        def slow(*args, **kw):  # the second command's call ends only after admission wrote its `why`
            if args[0] == "resume" and args[-1] == "second" and not claimed.is_set():
                claimed.set()
                noted.wait(30)
            return fleet(*args, **kw)

        def between():  # admission read the record and has not written yet: B ends, you resume A again
            if not threads:
                self.fleet_set("B", status="DONE")
                threads.append(threading.Thread(
                    target=lambda: got.append(tc.node_cmd("camp-1", "A", "resume", ["second"]))))
                threads[0].start()
                claimed.wait(30)
            return machine()
        with mock.patch.object(tc, "fleet", slow), mock.patch.object(tc, "machine", between), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.tick()
            noted.set()
            threads[0].join(30)
        self.assertEqual(got, [1])
        self.assertIsNone(self.a()["queued_resume"])
        self.at(self.clock + tc.START_LOST_S + 1)
        self.tick()
        self.assertEqual(self.sent(), [["resume", "A", "--", "second"]])

    def test_two_resumes_for_the_last_slot_give_it_to_one(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), retries=0)
        self.tick()
        self.fleet_set("A", status="ABORTED")
        self.fleet_set("B", status="ABORTED")
        self.run_main("pause", "camp-1")
        self.tick()
        self.run_main("resume", "camp-1")
        self.fleet_set("OTHER", status="RUNNING")
        real, out = tc.fleet, []

        def racing(*args, **kw):
            if args[0] == "resume" and not out:
                out.append("")
                out[0] = self.run_main("resume", "camp-1", "B")
                self.tick()
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", racing):
            self.run_main("resume", "camp-1", "A")
        self.assertIn("queued", out[0])
        self.assertEqual([c[1] for c in self.calls("resume")], ["A"])
        self.assertEqual(self.started(), ["A", "B"])

    def test_resume_takes_the_new_cap_on_a_running_campaign(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]))
        self.tick()
        with mock.patch.object(tc, "sup_alive", lambda rec: True):
            tc.update("camp-1", lambda r: r.update(supervisor_pid=4242))
            self.assertIn("nothing to resume", self.run_main("resume", "camp-1", code=1))
            self.cap = 3
            self.assertIn("fleet cap 2 -> 3", self.run_main("resume", "camp-1"))
            self.assertEqual(self.rec()["cap"], 3)
            self.tick()
            self.assertEqual(self.started(), ["A", "B", "C"])
            self.cap = 2
            self.run_main("resume", "camp-1")
            self.tick()
        self.assertEqual((self.rec()["cap"], self.calls("stop")), (2, []))

    def test_resume_with_a_config_that_does_not_resolve_changes_nothing(self):
        self.campaign(self.plan([node("A")]))
        self.run_main("pause", "camp-1")
        before = self.rec()

        def broken(repo):
            raise RuntimeError("config.yaml: bad YAML")
        with mock.patch.object(tc, "resolve_config", broken):
            self.assertIn("bad YAML", self.run_main("resume", "camp-1", code=1))
        self.assertEqual(self.rec(), before)


class Caps(Base):
    def test_max_usd_caps_and_resume_raises_it(self):
        self.campaign(self.plan([node("A"), node("B")]), max_usd=5, max_weight=2)
        self.tick()
        self.fleet_set("A", runs=[{"start": 1, "usd": 5.2}])
        self.tick()
        r = self.rec()
        self.assertEqual((r["state"], r["reason"]), ("CAPPED", "cap: max_usd 5 reached ($5.20)"))
        self.fleet_set("A", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["A"])
        c = tc.status_body()["campaigns"][0]
        self.assertEqual(c["needs_you"][0]["kind"], "cap")
        self.assertEqual(c["needs_you"][0]["actions"],
                         [{"label": "Resume", "fill": "/tempo:campaign resume camp-1 --max-usd  --max-hours "}])
        self.assertIn("still over its cap", self.run_main("resume", "camp-1", code=1))
        self.assertIn("CAMPAIGN: camp-1 RUNNING", self.run_main("resume", "camp-1", "--max-usd", "20"))
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])

    def test_max_hours(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), max_hours=1)
        self.tick()
        self.at(self.clock + 3700)
        self.tick()
        self.assertEqual(self.rec()["state"], "CAPPED")
        self.assertTrue(self.rec()["reason"].startswith("cap: max_hours 1 reached"))



class UsageReadings(Base):
    """tempo_usage.py: the status line that keeps the account's usage, and what the campaign reads of it."""

    def test_record_keeps_rate_limits_per_config_dir_and_prints_a_status_line(self):
        rl = {"five_hour": {"used_percentage": 42, "resets_at": self.clock + 3600},
              "seven_day": {"used_percentage": 59.5, "resets_at": self.clock + 3 * 86400}}
        r = subprocess.run([PY, str(SCRIPTS / "tempo_usage.py"), "record"], input=json.dumps({"rate_limits": rl}),
                           capture_output=True, text=True, env={**self.env, "TEMPO_FLEET": "AV-1"}, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout.strip(), r"^TEMPO AV-1  5h 42% @\d\d:\d\d · 7d 59.5% @\w+ \d\d:\d\d$")
        mine = tc.tempo_state.record("usage", os.path.realpath(self.tmp / "claude-home"))
        self.assertEqual(mine["five_hour"]["used_pct"], 42.0)
        self.assertEqual(mine["seven_day"]["source"], "statusline")
        # no rate_limits yet (before the session's first reply), or junk: the line still prints, nothing is lost
        for given in ("{}", "not json"):
            r = subprocess.run([PY, str(SCRIPTS / "tempo_usage.py"), "record"], input=given, capture_output=True,
                               text=True, env=self.env, timeout=60)
            self.assertEqual(r.returncode, 0)
            self.assertIn("5h 42%", r.stdout)
        r = subprocess.run([PY, str(SCRIPTS / "tempo_usage.py"), "show"], capture_output=True, text=True,
                           env=self.env, timeout=60)
        self.assertIn("USAGE: five_hour 42% resets", r.stdout)

    def test_the_freshest_source_wins_per_window(self):
        import tempo_usage
        home = self.tmp / "claude-home"
        home.mkdir()
        cache = home / "statusline-rate-limits.json"  # a status line's own cache (read only), aged by its mtime
        cache.write_text(json.dumps({"five_hour": {"used_percentage": 80, "resets_at": 1}}))
        os.utime(cache, (self.clock - 60, self.clock - 60))
        tempo_usage.store({"five_hour": {"used_pct": 30, "resets_at": 2}, "seven_day": {"used_pct": 10}},
                          self.clock - 600, "statusline")
        got = tempo_usage.readings()
        self.assertEqual((got["five_hour"]["used_pct"], got["five_hour"]["source"]), (80.0, "statusline cache"))
        self.assertEqual(got["seven_day"]["used_pct"], 10.0)
        tempo_usage.store({"five_hour": {"used_pct": 5}}, self.clock - 900, "stream")  # older: not kept
        self.assertEqual(tempo_usage.readings()["five_hour"]["used_pct"], 80.0)

    def test_utilization_is_a_fraction_or_a_percent_and_a_rejection_is_full(self):
        import tempo_usage
        tempo_usage.record_events([{"rateLimitType": "five_hour", "utilization": 0.5, "status": "allowed"},
                                   {"rateLimitType": "seven_day", "utilization": 97, "status": "allowed_warning"},
                                   {"rateLimitType": "overage", "status": "rejected"},
                                   {"status": "rejected"}], self.clock)
        got = tempo_usage.readings()
        self.assertEqual((got["five_hour"]["used_pct"], got["seven_day"]["used_pct"]), (50.0, 97.0))
        tempo_usage.record_events([{"rateLimitType": "five_hour", "status": "rejected", "resetsAt": 5}],
                                  self.clock + 1)
        self.assertEqual(tempo_usage.readings()["five_hour"]["used_pct"], 100.0)


    def test_an_old_event_read_late_never_lowers_a_newer_reading(self):
        # worker B's status line read 97% two minutes ago; headless worker A ends now, and its only event (from its
        # start, 3 h ago, 40%) is stamped with the log's time: it must not stand in for the 97%
        import tempo_usage
        reset = self.clock + 3600
        tempo_usage.store({"five_hour": {"used_pct": 97, "resets_at": reset}}, self.clock - 120, "statusline")
        tempo_usage.record_events([{"rateLimitType": "five_hour", "utilization": 0.4, "status": "allowed",
                                    "resetsAt": reset}], self.clock)
        got = tempo_usage.readings()["five_hour"]
        self.assertEqual((got["used_pct"], got["source"], got["at"]), (97.0, "statusline", self.clock))
        # an event of the window before (it reset earlier) never replaces this window's reading
        tempo_usage.record_events([{"rateLimitType": "five_hour", "utilization": 0.1, "resetsAt": reset - 5 * 3600}],
                                  self.clock + 1)
        self.assertEqual(tempo_usage.readings()["five_hour"]["used_pct"], 97.0)
        # a newer window (a later reset) does
        tempo_usage.record_events([{"rateLimitType": "five_hour", "utilization": 0.03, "resetsAt": reset + 5 * 3600}],
                                  self.clock + 2)
        self.assertEqual(tempo_usage.readings()["five_hour"]["used_pct"], 3.0)
        self.campaign(self.plan([node("A")]))
        tempo_usage.store({"five_hour": {"used_pct": 97, "resets_at": reset + 5 * 3600}}, self.clock - 60, "statusline")
        tempo_usage.record_events([{"rateLimitType": "five_hour", "utilization": 0.4, "resetsAt": reset + 5 * 3600}],
                                  self.clock)
        self.tick()
        self.assertEqual((self.rec()["state"], self.started()), ("LIMIT", []))


class UsageLimits(Base):
    """Section 3b: the campaign waits out the account's usage limit (LIMIT) and resumes by itself."""

    def usage(self, five=None, seven=None, age=0, five_reset=2 * 3600, seven_reset=3 * 86400):
        import tempo_usage
        vals = {}
        if five is not None:
            vals["five_hour"] = {"used_pct": five, "resets_at": self.clock + five_reset}
        if seven is not None:
            vals["seven_day"] = {"used_pct": seven, "resets_at": self.clock + seven_reset}
        tempo_usage.store(vals, self.clock - age, "statusline")

    def test_a_threshold_crossed_with_two_running_nodes_lets_them_finish_and_resumes_at_the_reset(self):
        self.usage(five=50, seven=20)
        self.campaign(self.plan([node(x) for x in "ABC"]), max_weight=4, limit_pause_running=False)
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])
        mem = {}
        tc.watch_step(mem, 0)
        t0 = self.clock
        self.usage(five=96, seven=20)
        self.tick()
        r = self.rec()
        self.assertEqual(r["state"], "LIMIT")
        self.assertEqual(r["reason"], f"usage five_hour 96% (max 95); resumes at {tc.hhmm(t0 + 7200)}")
        self.assertEqual(self.calls("stop"), [])  # the running nodes are never stopped
        self.assertEqual(self.calls("pause"), [])  # nor paused, with limit_pause_running off
        self.assertEqual((self.st("A"), self.st("B")), ("RUNNING", "RUNNING"))
        c = tc.status_body()["campaigns"][0]
        self.assertEqual(c["state"], "LIMIT")
        self.assertEqual(c["limit"], {"window": "five_hour", "used_pct": 96.0, "resets_at": t0 + 7200,
                                      "reason": r["reason"], "source": "usage", "since": t0})
        self.assertEqual(c["usage"]["state"], "fresh")
        self.assertEqual(c["usage"]["five_hour"]["used_pct"], 96.0)
        self.assertEqual(c["usage"]["age_s"], 0.0)
        self.assertEqual(sorted(c["usage"]["five_hour"]), ["age_s", "resets_at", "source", "used_pct"])
        self.assertEqual(tc.watch_step(mem, 0)[0][-1], f"CAMPAIGN: camp-1 LIMIT 0/3 {r['reason']}")
        self.fleet_set("A", status="DONE")
        self.fleet_set("B", status="DONE")
        self.at(t0 + 3600)  # no worker runs to keep the reading fresh: an old 96% still holds until its reset
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])  # their weight is free, but nothing new starts
        self.assertEqual((self.st("A"), self.st("B"), self.st("C")), ("DONE", "DONE", "READY"))
        self.assertEqual(tc.watch_step(mem, 0)[0], ["NODE: camp-1/A DONE A", "NODE: camp-1/B DONE B"])
        self.at(t0 + 7201)  # the window reset: the old reading counts 0%
        self.usage(five=2, seven=21, five_reset=5 * 3600)  # and a fresh one came
        self.tick()
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertEqual(tc.watch_step(mem, 0)[0], ["CAMPAIGN: camp-1 RUNNING 2/3 resumed: the five_hour window reset"])

    def test_the_weekly_window_and_per_window_thresholds(self):
        self.usage(five=20, seven=97, seven_reset=3 * 86400)
        self.campaign(self.plan([node("A")]))
        self.tick()
        r = self.rec()
        self.assertEqual((r["state"], r["limit"]["window"]), ("LIMIT", "seven_day"))
        self.assertIn("usage seven_day 97% (max 95); resumes at ", r["reason"])
        self.assertRegex(r["reason"], r"resumes at \w{3} \d\d \w{3} \d\d:\d\d$")  # days away: the day too
        self.assertEqual(tc.status_body()["campaigns"][0]["limit"]["resets_at"], self.clock + 3 * 86400)
        # both windows over: the one that resets last is what the campaign waits on
        self.usage(five=99, seven=97)
        self.tick()
        self.assertEqual(self.rec()["limit"]["window"], "seven_day")
        s = tc.merge_settings({"usage_max_pct": {"seven_day": 99}})
        self.assertEqual(tc.thresholds(s), {"five_hour": 95.0, "seven_day": 99.0})
        self.assertEqual(tc.thresholds(tc.merge_settings({"usage_max_pct": 90})), {"five_hour": 90.0,
                                                                                    "seven_day": 90.0})
        self.assertEqual(tc.thresholds(tc.merge_settings({"usage_max_pct": None})), {})

    def test_a_campaign_with_the_threshold_off_ignores_the_readings(self):
        self.usage(five=99, seven=99)
        self.campaign(self.plan([node("A")]), usage_max_pct=None)
        self.tick()
        self.assertEqual((self.rec()["state"], self.started()), ("RUNNING", ["A"]))

    def test_a_stale_reading_is_unknown_one_node_at_a_time_until_a_fresh_one(self):
        self.usage(five=50, seven=20, age=20 * 60)  # 20 min old: the use now is unknown
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]))
        self.tick()
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual(self.started(), ["A"])
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], "waits: no fresh usage reading; one node at a time")
        self.tick()
        self.assertEqual(self.started(), ["A"])
        self.assertEqual(self.rec()["hold"], "usage unknown: the last reading is 20 min old; one node at a time")
        self.assertEqual(tc.status_body()["campaigns"][0]["usage"]["state"], "stale")
        self.assertTrue(tc.status_body()["campaigns"][0]["usage"]["one_at_a_time"])
        self.usage(five=40, seven=20)  # A's status line brought a fresh one
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertIsNone(self.rec()["hold"])

    def test_no_reading_at_all_holds_nothing(self):
        self.campaign(self.plan([node(x, lane="S") for x in "AB"]))
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])

    def test_a_worker_fleet_gave_up_on_is_resumed_after_the_reset_then_needs_you(self):
        self.campaign(self.plan([node("A"), node("B")]), max_weight=2, limit_max_waits=2)
        self.tick()
        self.assertEqual(self.started(), ["A"])
        t0 = self.clock
        self.fleet_set("A", status="STALLED", reason="usage limit resets at X, past the 6 h cap",
                       limit_reset_at=t0 + 8 * 3600)
        self.tick()
        r = self.rec()
        self.assertEqual(r["state"], "LIMIT")  # not failed, not capped: the campaign waits
        self.assertEqual(r["reason"], f"usage limit: fleet gave up on A; the campaign resumes it at "
                                      f"{tc.when(t0 + 8 * 3600, t0)} (wait 1 of 2)")
        self.assertEqual(self.started(), ["A"])  # A's weight is free; B waits for the reset too
        self.assertEqual([n["kind"] for n in tc.status_body()["campaigns"][0]["needs_you"]], [])
        self.at(t0 + 8 * 3600 + 1)
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])
        self.assertEqual(self.rec()["nodes"]["A"]["limit_waits"], 1)
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.tick()  # fleet runs it again: never resumed twice for one stall
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])
        self.assertEqual(self.st("A"), "RUNNING")
        # it gives up again, no reset known: resumed 15 min after it stalled
        t1 = self.clock
        self.fleet_set("A", status="STALLED", reason="usage limit: gave up after 4 resumes", limit_reset_at=None)
        self.tick()
        self.assertEqual(self.rec()["limit"]["resets_at"], t1 + tc.STALLED_RESET_S)
        self.at(t1 + tc.STALLED_RESET_S + 1)
        self.tick()
        self.assertEqual(len(self.calls("resume")), 2)
        self.fleet_set("A", status="STALLED", reason="usage limit: gave up after 4 resumes")
        self.tick()  # limit_max_waits (2) used: a need for you, and the campaign runs on
        c = tc.status_body()["campaigns"][0]
        self.assertEqual(c["state"], "RUNNING")
        self.assertEqual(c["needs_you"][0]["kind"], "stalled")
        self.assertIn("the campaign waited out 2 resets", c["needs_you"][0]["text"])
        self.assertEqual(len(self.calls("resume")), 2)

    def stall_a(self, reset_in, **settings):
        self.campaign(self.plan([node("A")]), **settings)
        self.tick()
        self.fleet_set("A", status="STALLED", reason="usage limit resets at X, past the 6 h cap",
                       limit_reset_at=self.clock + reset_in)
        self.tick()

    def test_a_resume_claim_cut_off_by_a_supervisor_crash_is_taken_again(self):
        self.stall_a(3600)
        t0 = self.clock
        self.assertEqual(self.rec()["state"], "LIMIT")
        real = tc.fleet

        def killed(*args, **kw):  # the supervisor dies after its claim, before `fleet resume` runs
            if args[0] == "resume":
                raise KeyboardInterrupt
            return real(*args, **kw)
        self.at(t0 + 3700)
        with mock.patch.object(tc, "fleet", killed), self.assertRaises(KeyboardInterrupt):
            self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["limit_waits"], n["limit_resume_at"]), (1, t0 + 3700))
        self.at(t0 + 3760)  # a new supervisor: the claim is young, its resume may still run
        self.tick()
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(tc.status_body()["campaigns"][0]["needs_you"], [])
        self.at(t0 + 3700 + tc.START_LOST_S + 1)  # fleet never moved it: the claim was lost; take it again
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])
        self.assertEqual(self.rec()["nodes"]["A"]["limit_waits"], 1)  # one wait, counted once
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])

    def test_a_refused_resume_uses_no_wait_and_is_tried_again_later_then_needs_you(self):
        self.fleet_conf(resume_fails=True)
        t0 = self.clock
        self.stall_a(-10, limit_max_waits=3)  # its reset passed: the resume is due at once
        for k in range(1, 4):  # back-to-back polls: one refused resume, then it waits LIMIT_RETRY_S
            self.at(t0 + 60 * k)
            self.tick()
        self.assertEqual(len(self.calls("resume")), 1)
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["limit_waits"], n["limit_refused"]["n"]), (0, 1))
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual(tc.status_body()["campaigns"][0]["needs_you"], [])  # it is tried again
        for k in (1, 2):
            self.at(t0 + 60 * 3 + tc.LIMIT_RETRY_S * k)
            self.tick()
        self.assertEqual(len(self.calls("resume")), 3)
        self.at(self.clock + tc.LIMIT_RETRY_S * 2)
        self.tick()
        self.assertEqual(len(self.calls("resume")), 3)  # refused LIMIT_REFUSALS times: it is yours
        self.assertEqual(self.rec()["nodes"]["A"]["limit_waits"], 0)
        need = tc.status_body()["campaigns"][0]["needs_you"]
        self.assertEqual(need[0]["kind"], "stalled")
        self.assertTrue(need[0]["text"].endswith("; fleet refused to resume it 3 times: tempo_fleet: A cannot be "
                                                 "resumed; read the worker's screen first"), need[0]["text"])
        self.assertNotIn("waited out", need[0]["text"])

    def test_the_resume_at_a_reset_waits_for_a_free_slot(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "AB"]))
        self.tick()
        t0 = self.clock
        self.fleet_set("A", status="STALLED", reason="usage limit: gave up", limit_reset_at=t0 + 5)
        self.fleet_set("OTHER", status="RUNNING")
        self.tick()
        for dt in (10, 200, 400):
            self.at(t0 + dt)
            self.tick()
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(self.rec()["nodes"]["A"]["limit_waits"], 0)
        self.fleet_set("OTHER", status="DONE")
        self.tick()
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])
        self.assertEqual(self.rec()["nodes"]["A"]["limit_waits"], 1)

    def test_the_resume_at_a_reset_leaves_a_waiting_node_its_slot(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "AB"]))
        self.tick()
        t0 = self.clock
        self.fleet_set("A", status="STALLED", reason="usage limit: gave up", limit_reset_at=t0 + 5)
        self.ask("B")
        self.fleet_set("OTHER", status="RUNNING")
        self.tick()
        self.at(t0 + 10)
        self.tick()
        self.assertEqual(self.calls("resume"), [])
        self.assertIn("SENT: B", self.run_main("answer", "camp-1", "B", "--", "yes"))
        self.tick()
        self.assertEqual(self.calls("resume"), [])
        self.fleet_set("OTHER", status="DONE")
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])

    def test_a_timed_out_resume_at_a_reset_takes_the_slot_for_that_tick(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "AB"]))
        self.tick()
        t0 = self.clock
        for k in "AB":
            self.fleet_set(k, status="STALLED", reason="usage limit: gave up", limit_reset_at=t0 + 5)
        self.fleet_set("OTHER", status="RUNNING")
        self.tick()
        real, sent = tc.fleet, []

        def fleet(*args, **kw):
            if args[0] == "resume":
                sent.append(args[1])
                return subprocess.CompletedProcess(args, 127, "", "timed out")
            return real(*args, **kw)
        self.at(t0 + 10)
        with mock.patch.object(tc, "fleet", fleet):
            self.tick()
        self.assertEqual(len(sent), 1)

    def stall(self, key):
        self.fleet_set(key, status="STALLED", reason="usage limit: gave up", limit_reset_at=self.clock + 5)

    def test_the_resume_at_a_reset_leaves_a_node_with_a_queued_command_to_admission(self):
        self.cap = 2
        self.campaign(self.plan([node("A", lane="S")]))
        self.tick()
        t0 = self.clock
        self.stall("A")
        self.fleet_set("OTHER", status="RUNNING")
        self.tick()

        def go(r):
            n = r["nodes"]["A"]
            n["queued_resume"] = {"verb": "resume", "words": "use plan B", "moves": n["fleet_moves"],
                                  "sent_at": None, "why": None}
        tc.update("camp-1", go)
        self.at(t0 + 10)
        self.tick()
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--", "use plan B"]])

    def test_words_for_a_stall_not_polled_yet_are_sent_once(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "AB"]))
        self.tick()
        t0 = self.clock
        self.tick()
        self.stall("A")
        self.fleet_set("OTHER", status="RUNNING")  # A is still stored RUNNING
        self.assertIn("SENT: A", self.run_main("resume", "camp-1", "A", "--", "use", "plan", "B"))
        self.at(t0 + 10)
        self.tick()
        self.tick()
        self.assertEqual(self.calls("resume"), [["resume", "A", "--", "use plan B"]])

    def test_a_command_that_took_the_slot_since_the_tick_read_it_stops_the_resume_at_a_reset(self):
        self.cap = 3
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), retries=0)
        self.tick()
        t0 = self.clock
        self.stall("A")
        self.fleet_set("C", status="ABORTED")
        self.tick()
        self.fleet_set("OTHER", status="RUNNING")
        self.at(t0 + 10)
        fl = tc.fleet_records()

        def claim(r):
            n = r["nodes"]["C"]
            n["queued_resume"] = {"verb": "resume", "words": "", "moves": n["fleet_moves"], "sent_at": self.clock,
                                  "why": None}
        tc.update("camp-1", claim)
        self.assertFalse(tc.resume_stalled("camp-1", "A", fl, {"A"}))
        self.assertEqual(self.calls("resume"), [])

    def test_a_third_refusal_that_timed_out_still_takes_the_slot_for_that_tick(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "AB"]))
        self.tick()
        self.tick()
        t0 = self.clock
        self.stall("A")
        self.stall("B")
        self.fleet_set("OTHER", status="RUNNING")
        self.tick()

        def refused(r):
            n = r["nodes"]["A"]
            n["limit_refused"] = {"moves": n["fleet_moves"], "at": 0, "n": tc.LIMIT_REFUSALS - 1, "why": "no"}
        tc.update("camp-1", refused)
        self.at(t0 + 10)
        real, sent = tc.fleet, []

        def timed_out(*args, **kw):
            if args[0] != "resume":
                return real(*args, **kw)
            sent.append(args[1])
            return subprocess.CompletedProcess(args, 127, "", "timed out")
        with mock.patch.object(tc, "fleet", timed_out):
            self.tick()
        self.assertEqual(sent, ["A"])

    def test_words_for_a_stall_are_refused_while_its_reset_resume_runs(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "AB"]))
        self.tick()
        self.tick()
        t0 = self.clock
        self.stall("A")
        self.tick()
        self.at(t0 + 10)
        out = []
        with self.inside(("resume", "A"), lambda: out.append(
                self.run_main("resume", "camp-1", "A", "--", "w", code=1))):
            self.tick()
        self.assertIn("A is being resumed now", out[0])
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"]])

    def test_the_stale_reading_rule_is_off_with_the_threshold_off(self):
        self.usage(five=50, seven=20, age=60 * 60)
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), usage_max_pct=None)
        self.tick()
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertIsNone(self.rec()["hold"])
        use = tc.status_body()["campaigns"][0]["usage"]
        self.assertEqual((use["state"], use["one_at_a_time"]), ("stale", False))  # the view says no such rule

    def test_a_stale_reading_holds_one_node_at_a_time_for_hold_max_minutes_at_most(self):
        # a headless campaign: no status line, events with no use; a fresh reading may never come
        self.usage(five=50, seven=20, age=60 * 60)
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), hold_max_minutes=30)
        t0 = self.clock
        self.tick()
        self.at(t0 + 29 * 60)
        self.tick()
        self.assertEqual(self.started(), ["A"])
        self.assertTrue(self.rec()["hold"].startswith("usage unknown"))
        self.assertTrue(tc.status_body()["campaigns"][0]["usage"]["one_at_a_time"])
        self.at(t0 + 30 * 60)
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.assertIsNone(self.rec()["hold"])
        self.assertFalse(tc.status_body()["campaigns"][0]["usage"]["one_at_a_time"])  # lifted: the view says so
        self.usage(five=40, seven=20)  # a fresh one: the next stale spell holds one at a time anew
        self.tick()
        self.assertIsNone(self.rec()["stale_since"])

    def test_a_resumed_stall_keeps_its_weight_so_nothing_starts_over_it(self):
        self.campaign(self.plan([node("A"), node("B")]), max_weight=2)
        self.tick()
        t0 = self.clock
        self.fleet_set("A", status="STALLED", reason="usage limit resets at X, past the 6 h cap",
                       limit_reset_at=t0 + 8 * 3600)
        self.tick()
        self.assertEqual(self.rec()["state"], "LIMIT")
        self.at(t0 + 8 * 3600 + 1)
        self.tick()  # fleet resume ignores the cap: A's weight is taken in this same tick
        self.assertEqual((self.calls("resume"), self.started()), ([["resume", "A", "--by", "campaign:camp-1"]], ["A"]))
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], "waits for weight (w2+2 over 2)")
        self.tick()
        self.assertEqual((self.st("A"), self.started()), ("RUNNING", ["A"]))

    def test_a_resumed_stall_keeps_its_fleet_slot(self):
        self.cap = 1
        self.campaign(self.plan([node("A", lane="S"), node("B", lane="S")]), max_weight=10)
        self.tick()
        t0 = self.clock
        self.fleet_set("A", status="STALLED", reason="usage limit resets at X, past the 6 h cap",
                       limit_reset_at=t0 + 3600)
        self.tick()
        self.at(t0 + 3601)
        self.tick()
        self.assertEqual((self.calls("resume"), self.started()), ([["resume", "A", "--by", "campaign:camp-1"]], ["A"]))
        self.assertEqual(self.rec()["nodes"]["B"]["reason"], "waits for a fleet slot (1 of 1 busy), repo limit: A")

    def test_a_worker_parked_at_limit_keeps_its_weight_and_slot_after_the_reset(self):
        # fleet wakes it after its own slot_wait, maybe later than the campaign leaves LIMIT
        self.campaign(self.plan([node("A"), node("B")]), max_weight=2)
        self.tick()
        t0 = self.clock
        self.fleet_set("A", status="LIMIT", limit_until=t0 + 600)
        self.tick()
        self.assertEqual((self.rec()["state"], self.st("A")), ("LIMIT", "LIMIT"))
        self.at(t0 + 601)
        self.tick()
        self.assertEqual((self.rec()["state"], self.started()), ("RUNNING", ["A"]))
        self.assertEqual(tc.status_body()["campaigns"][0]["weight"]["used"], 2)
        self.cap = 1
        self.campaign(self.plan([node("A2", lane="S"), node("B2", lane="S")], cid="camp-2"), max_weight=10)
        self.tick("camp-2")
        self.fleet_set("A2", status="LIMIT", limit_until=self.clock + 600)
        self.tick("camp-2")
        self.at(self.clock + 601)
        self.tick("camp-2")
        self.assertEqual(self.rec("camp-2")["state"], "RUNNING")
        self.assertEqual(self.started(), ["A", "A2"])
        self.assertEqual(self.rec("camp-2")["nodes"]["B2"]["reason"], "waits for a fleet slot (1 of 1 busy), repo limit: A2")

    def test_a_stale_reading_after_a_long_pause_still_starts_one_node_at_a_time(self):
        # the stale clock runs only while the campaign runs: a pause does not use up hold_max_minutes
        self.usage(five=80, seven=20)
        self.campaign(self.plan([node(x, lane="S") for x in "ABCDEF"]), hold_max_minutes=30)
        t0 = self.clock
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])
        self.run_main("pause", "camp-1")
        for m in (20, 45, 70):
            self.at(t0 + m * 60)
            self.tick()
        self.assertIsNone(self.rec()["stale_since"])
        for k in "ABC":
            self.fleet_set(k, status="DONE")
        self.run_main("resume", "camp-1")
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C", "D"])
        self.assertEqual(self.rec()["nodes"]["E"]["reason"], "waits: no fresh usage reading; one node at a time")

    def test_a_stale_reading_stays_stale_through_a_stop_and_a_resume(self):
        self.usage(five=80, seven=20)
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), hold_max_minutes=30)
        t0 = self.clock
        self.tick()
        self.tick()
        self.at(t0 + 20 * 60)
        self.tick()
        self.assertIsNotNone(self.rec()["stale_since"])
        self.run_main("stop", "camp-1")
        self.at(t0 + 140 * 60)
        self.run_main("resume", "camp-1")
        self.tick()
        resumed = [c[1] for c in self.calls("resume")]
        self.assertEqual(len(resumed), 1)
        self.assertEqual([self.rec()["nodes"][x]["reason"] for x in "ABC" if x not in resumed],
                         ["waits: no fresh usage reading; one node at a time"] * 2)

    def test_the_watcher_tells_of_a_stall_the_campaign_stopped_resuming(self):
        self.stall_a(3600, limit_max_waits=1)
        mem = {}
        first = tc.watch_step(mem, 0)[0]
        self.assertFalse([x for x in first if x.startswith("NEEDS YOU")], first)
        self.at(self.clock + 3700)
        self.tick()
        self.tick()
        tc.watch_step(mem, 0)
        self.fleet_set("A", status="STALLED", reason="usage limit: gave up after 4 resumes")
        self.tick()  # its one wait is used: a need, which a NODE: line alone would not tell
        lines = tc.watch_step(mem, 0)[0]
        self.assertIn("NEEDS YOU: camp-1 stalled: A stalled: usage limit: gave up after 4 resumes; the campaign "
                      "waited out 1 resets (campaign.limit_max_waits); read the worker's screen first", lines)
        self.tick()
        self.assertEqual(tc.watch_step(mem, 0)[0], [])  # told once

    def test_the_watcher_tells_of_a_stall_fleet_refused_to_resume(self):
        self.fleet_conf(resume_fails=True)
        t0 = self.clock
        self.stall_a(-10)
        mem = {}
        got = list(tc.watch_step(mem, 0)[0])
        for k in range(4):
            self.at(t0 + 60 + tc.LIMIT_RETRY_S * k)
            self.tick()
            got += tc.watch_step(mem, 0)[0]
        self.assertEqual(len(self.calls("resume")), 3)
        needs = [x for x in got if x.startswith("NEEDS YOU")]
        self.assertEqual(len(needs), 1, got)
        self.assertTrue(needs[0].startswith("NEEDS YOU: camp-1 stalled: A stalled: "), needs[0])
        self.assertTrue(needs[0].endswith("; fleet refused to resume it 3 times: tempo_fleet: A cannot be resumed; "
                                          "read the worker's screen first"), needs[0])

    def test_skip_stop_never_loses_a_worker_whose_retry_by_fleet_resume_still_runs(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), retries=1)
        self.tick()
        self.fleet_set("A", status="FAILED")
        real, out = tc.fleet, []

        def racing(*args, **kw):  # you skip A while admission's retry runs its `fleet resume`
            if args[0] == "resume" and not out:
                out.append(self.run_main("skip", "camp-1", "A", "--stop", code=1))
                out.append(self.run_main("replan", "camp-1", self.write_plan(self.plan([node("B")]), "next.json"),
                                         "--stop", code=1))
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", racing):
            self.tick()
        self.assertIn("A is being resumed by the fleet now; try again in a minute", out[0])
        self.assertEqual(sorted(self.rec()["nodes"]), ["A", "B"])  # the replan was not applied
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")
        self.assertEqual(self.calls("stop"), [])
        self.assertIn("STOP: A ABORTED", self.run_main("skip", "camp-1", "A", "--stop"))
        self.assertEqual(self.st("A"), "SKIPPED")

    def test_a_pause_during_limit_wins_and_holds_retries_and_resumes(self):
        self.usage(five=97)
        self.campaign(self.plan([node("A"), node("B")]))
        r = self.rec()
        r["nodes"]["A"].update(status="FAILED", reason="boom", started_at=self.clock - 60, ended_at=self.clock,
                               fleet_created=self.clock - 60)
        tc._save(r)
        self.fleet_set("A", status="FAILED", created=self.clock - 60)
        self.tick()
        self.assertEqual(self.rec()["state"], "LIMIT")
        self.assertEqual(self.calls("resume") + self.calls("start"), [])  # LIMIT holds the automatic retry
        self.assertIn("waits out a usage limit", self.run_main("resume", "camp-1", code=1))
        self.run_main("pause", "camp-1")
        self.tick()
        self.assertEqual(self.rec()["state"], "PAUSED")  # pause wins; the limit is still shown
        self.assertEqual(tc.status_body()["campaigns"][0]["limit"]["window"], "five_hour")
        self.at(self.clock + 3 * 3600)  # the reset passed: still PAUSED, nothing starts or retries
        self.tick()
        self.assertEqual(self.rec()["state"], "PAUSED")
        self.assertIsNone(tc.status_body()["campaigns"][0]["limit"])
        self.assertEqual(self.calls("resume") + self.calls("start"), [])
        self.run_main("resume", "camp-1")
        self.usage(five=10)
        self.tick()
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual([c[:2] for c in self.calls("resume")], [["resume", "A"]])  # the retry runs now
        self.assertEqual(self.started(), ["B"])

    def test_a_pause_lets_running_nodes_go_on(self):
        self.campaign(self.plan([node("A"), node("B")]), max_weight=2)
        self.tick()
        self.run_main("pause", "camp-1")
        self.fleet_set("A", status="DONE")
        self.tick()
        self.assertEqual((self.st("A"), self.started(), self.calls("stop")), ("DONE", ["A"], []))


class LimitPause(Base):
    """#258: at a usage window's LIMIT the campaign pauses its running nodes and resumes them at the reset."""

    def usage(self, five, reset=2 * 3600):
        import tempo_usage
        tempo_usage.store({"five_hour": {"used_pct": five, "resets_at": self.clock + reset}}, self.clock, "statusline")

    def running(self, names="ABC", **settings):
        settings.setdefault("max_weight", 4)
        self.usage(50)
        self.campaign(self.plan([node(x) for x in names]), **settings)
        self.tick()

    def limit(self):
        self.t0 = self.clock
        self.usage(96)
        self.tick()

    def reset(self):
        self.at(self.t0 + 7201)
        self.usage(2, 5 * 3600)
        self.tick()

    def paused(self, *keys):
        for k in keys:
            self.fleet_set(k, status="PAUSED")

    def keys(self, verb):
        return [c[1] for c in self.calls(verb)]

    def needs(self):
        return [n for n in tc.status_body()["campaigns"][0]["needs_you"] if n["kind"] == "stalled"]

    def test_readings_that_cannot_be_read_keep_the_limit_and_resume_nothing(self):
        self.running()
        self.limit()
        self.paused("A", "B")
        self.tick()
        self.at(self.t0 + 7201)
        unread = mock.patch.object(tc.tempo_usage, "readings", side_effect=tempo_state.StoreError("busy"))
        with unread:
            self.tick()
        self.assertEqual(self.keys("resume"), [])
        rec = self.rec()
        self.assertEqual((rec["state"], rec["limit"]["window"]), ("LIMIT", "five_hour"))
        self.assertIn("the usage readings cannot be read", rec["reason"])
        self.usage(2, 5 * 3600)
        self.tick()
        self.assertEqual(self.keys("resume"), ["A", "B"])
        self.assertEqual(self.rec()["state"], "RUNNING")

    def test_readings_that_cannot_be_read_resume_no_pause_of_a_capped_campaign(self):
        self.running()
        self.limit()
        self.paused("A", "B")
        tc.update("camp-1", lambda r: r.update(state="CAPPED", limit=None))
        with mock.patch.object(tc.tempo_usage, "readings", side_effect=tempo_state.StoreError("busy")):
            self.tick()
        self.assertEqual(self.keys("resume"), [])

    def test_limit_asks_for_one_pause_per_running_node_and_shows_it_pending(self):
        self.running()
        self.limit()
        self.assertEqual(self.calls("pause"), [["pause", "A", "--by", "campaign:camp-1"],
                                               ["pause", "B", "--by", "campaign:camp-1"]])
        self.tick()
        self.assertEqual(len(self.calls("pause")), 2)
        self.assertEqual(self.st("A"), "RUNNING")
        self.assertTrue(self.rec()["nodes"]["A"]["reason"].startswith("pause pending"))

    def test_queued_blocked_and_ci_wait_are_paused_and_a_waiting_node_only_once_it_runs(self):
        self.running("ABCD", max_weight=12)
        self.fleet_set("A", status="QUEUED")
        self.fleet_set("B", status="BLOCKED")
        self.fleet_set("C", status="WAITING")
        self.limit()
        self.assertEqual(sorted(self.keys("pause")), ["A", "B"])
        self.fleet_set("C", status="CI-WAIT")
        self.tick()
        self.assertEqual(sorted(self.keys("pause")), ["A", "B", "C"])

    def test_an_orphaned_running_node_is_paused_and_one_whose_worker_is_gone_is_not(self):
        self.running()
        self.fleet_set("A", shown="ORPHANED", worker_alive=True)
        self.fleet_set("B", shown="ORPHANED", worker_alive=False)
        self.limit()
        self.assertEqual(self.keys("pause"), ["A"])

    def test_an_account_limit_that_resets_later_does_not_hide_the_window(self):
        self.running()
        self.fleet_set("other", status="LIMIT", limit_until=self.clock + 9 * 3600)
        self.limit()
        self.assertEqual(self.rec()["limit"]["source"], "fleet")
        self.assertEqual(sorted(self.keys("pause")), ["A", "B"])

    def test_the_account_limit_alone_pauses_nothing(self):
        self.running()
        self.fleet_set("other", status="LIMIT", limit_until=self.clock + 3600)
        self.tick()
        self.assertEqual((self.rec()["state"], self.st("A")), ("LIMIT", "RUNNING"))
        self.assertEqual(self.calls("pause"), [])

    def test_a_worker_fleet_gave_up_on_pauses_nothing(self):
        self.running()
        self.fleet_set("A", status="STALLED", reason="usage limit: gave up", limit_reset_at=self.clock + 3600)
        self.tick()
        self.assertEqual(self.rec()["limit"]["source"], "gave-up")
        self.assertEqual(self.calls("pause"), [])

    def test_a_failed_pause_is_tried_again(self):
        self.running()
        self.fleet_conf(pause_fails=True)
        self.limit()
        self.fleet_conf(pause_fails=False)
        self.tick()
        self.assertEqual(sorted(self.keys("pause")), ["A", "A", "B", "B"])
        self.tick()
        self.assertEqual(len(self.keys("pause")), 4)

    def test_a_node_the_user_resumed_is_left_running_until_the_next_limit(self):
        self.running()
        self.limit()
        with self.fleet_locked() as s:
            s["records"]["A"].pop("pause")
        self.tick()
        self.assertEqual(sorted(self.keys("pause")), ["A", "B"])
        self.reset()
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.usage(96, 8 * 3600)  # the next window fills up too
        self.tick()
        self.assertEqual(self.keys("pause").count("A"), 2)

    def test_the_setting_off_lets_running_nodes_go_on(self):
        self.running(limit_pause_running=False)
        self.limit()
        self.assertEqual((self.rec()["state"], self.st("A"), self.st("B")), ("LIMIT", "RUNNING", "RUNNING"))
        self.assertEqual(self.calls("pause"), [])

    def test_saved_settings_without_the_key_pause(self):
        self.running()
        tc.update("camp-1", lambda r: r["settings"].pop("limit_pause_running"))
        self.limit()
        self.assertEqual(sorted(self.keys("pause")), ["A", "B"])

    def test_at_the_reset_every_paused_node_is_resumed_before_a_start(self):
        self.cap = 2
        self.running(max_weight=8)
        self.assertEqual(self.started(), ["A", "B"])
        self.limit()
        self.paused("A", "B")
        self.tick()
        self.assertEqual(self.calls("resume"), [])
        tc.update("camp-1", lambda r: r.update(cap=3))  # room for C, so the order of the calls shows
        before = len(self.calls())
        self.reset()
        verbs = [c[:2] for c in self.calls()[before:] if c[0] in ("resume", "start")]
        self.assertEqual(verbs, [["resume", "A"], ["resume", "B"], ["start", "C"]])
        self.assertEqual(self.calls("resume"), [["resume", "A", "--by", "campaign:camp-1"],
                                                ["resume", "B", "--by", "campaign:camp-1"]])
        self.assertEqual((self.st("A"), self.st("B"), self.rec()["nodes"]["A"]["limit_waits"]),
                         ("RUNNING", "RUNNING", 0))
        self.tick()
        self.assertEqual(len(self.calls("resume")), 2)

    def test_a_pending_pause_is_withdrawn_at_the_reset_and_a_user_pause_is_left(self):
        self.running()
        self.fleet_set("A", pause={"at": 1, "by": "you"}, status="PAUSED")
        self.limit()
        self.assertEqual(self.keys("pause"), ["B"])
        self.reset()
        self.assertEqual(self.keys("resume"), ["B"])
        self.assertEqual(self.st("A"), "PAUSED")

    def test_a_user_pause_on_top_of_the_campaigns_keeps_the_node_paused(self):
        self.running()
        self.limit()
        self.paused("A", "B")
        with self.fleet_locked() as s:
            s["records"]["A"]["pause"]["by"] = "you"
        self.reset()
        self.assertEqual(self.keys("resume"), ["B"])

    def test_a_take_over_after_the_tick_read_the_fleet_keeps_the_node_paused(self):
        self.running()
        self.limit()
        self.paused("A", "B")
        real = tc.fleet_records

        def read_then_take_over():
            got = real()
            with self.fleet_locked() as s:
                if s["records"]["A"].get("pause"):
                    s["records"]["A"]["pause"] = {"at": 9, "by": "you"}
            return got

        with mock.patch.object(tc, "fleet_records", read_then_take_over):
            self.reset()
        by_key = {x["key"]: x for x in tc.fleet_records()}
        self.assertEqual((by_key["A"]["status"], by_key["A"]["pause"]), ("PAUSED", {"at": 9, "by": "you"}))
        self.assertEqual(by_key["B"]["status"], "RUNNING")

    def test_a_worker_fleet_gave_up_on_that_you_paused_is_not_resumed_at_the_reset(self):
        self.running()
        self.fleet_set("A", status="STALLED", reason="usage limit: gave up", limit_reset_at=self.clock + 3600,
                       pause={"at": 1, "by": "you"})
        self.tick()
        self.at(self.clock + 3601)
        self.tick()
        self.tick()
        self.assertEqual(self.calls("resume"), [])

    def test_a_campaign_paused_by_you_resumes_nothing_until_resume(self):
        self.running()
        self.run_main("pause", "camp-1")
        self.tick()
        self.assertEqual(self.calls("pause"), [])
        self.run_main("resume", "camp-1")
        self.limit()
        self.paused("A", "B")
        self.run_main("pause", "camp-1")
        self.reset()
        self.assertEqual(self.calls("resume"), [])
        self.run_main("resume", "camp-1")
        self.tick()
        self.assertEqual(self.keys("resume"), ["A", "B"])

    def test_a_paused_node_keeps_its_weight_and_slot_once(self):
        self.running(max_weight=4)
        self.fleet_set("A", status="PAUSED", pause={"at": 1, "by": "you"}, shown="ORPHANED", worker_alive=False)
        self.fleet_set("B", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])
        r = self.rec()
        self.assertEqual(tc.held_weight(r), 4)
        by_key = {x["key"]: x for x in tc.fleet_records()}
        self.assertEqual(len(tc.slots_taken(r, list(by_key.values()))), 2)

    def test_one_paused_node_with_cap_two_leaves_room_for_one_start(self):
        self.cap = 2
        self.running("ABCD", max_weight=20)
        self.assertEqual(self.started(), ["A", "B"])
        self.fleet_set("A", status="PAUSED", pause={"at": 1, "by": "you"})
        self.fleet_set("B", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])

    def test_a_refused_resume_is_tried_again_and_then_needs_you(self):
        self.running()
        self.limit()
        self.paused("A", "B")
        self.fleet_set("B", pause={"at": 2, "by": "you"})
        self.fleet_conf(resume_fails=True)
        mem = {}
        tc.watch_step(mem, 0)
        self.reset()
        self.assertEqual(self.keys("resume"), ["A"])
        self.assertEqual(self.st("A"), "PAUSED")
        self.tick()
        self.assertEqual(len(self.keys("resume")), 1)  # not before LIMIT_RETRY_S
        for _ in range(4):
            self.at(self.clock + tc.LIMIT_RETRY_S + 1)
            self.tick()
        self.assertEqual(len(self.keys("resume")), tc.LIMIT_REFUSALS)
        need = self.needs()
        self.assertEqual([n["node"] for n in need], ["A"])
        self.assertIn("A cannot be resumed", need[0]["text"])
        self.assertEqual(need[0]["actions"][0]["label"], "Resume")
        told = [x for x in tc.watch_step(mem, 0)[0] if x.startswith("NEEDS YOU: camp-1 stalled:")]
        self.assertEqual(len(told), 1)
        self.assertEqual([x for x in tc.watch_step(mem, 0)[0] if "stalled" in x], [])
        self.fleet_conf(resume_fails=False)
        self.run_main("resume", "camp-1", "A")
        self.tick()
        self.assertEqual((self.st("A"), self.needs()), ("RUNNING", []))

    def test_a_new_limit_clears_an_earlier_refusal(self):
        self.running()
        self.limit()
        self.paused("A", "B")
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(pause_refused={"pause": 1, "at": 0, "n": 3, "why": "x"}))
        self.tick()
        self.assertIsNone(self.rec()["nodes"]["A"]["pause_refused"])

    def test_repair_during_limit_still_resumes_each_paused_node_once(self):
        self.running()
        self.limit()
        self.paused("A", "B")
        self.tick()
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        tc.update("camp-1", lambda r: r.update(supervisor_pid=dead.pid))
        self.assertIn("ORPHANED", self.run_main("status"))
        self.run_main("repair")
        self.tick()  # what the new supervisor runs: still LIMIT
        self.assertEqual((self.rec()["state"], self.st("A"), self.st("B")), ("LIMIT", "PAUSED", "PAUSED"))
        self.assertEqual(self.calls("resume"), [])
        self.reset()
        self.tick()
        self.assertEqual(self.keys("resume"), ["A", "B"])
        self.assertEqual(len(self.keys("pause")), 2)

    def capped_at_limit(self):
        self.running(max_hours=1)
        self.limit()
        self.paused("A", "B")
        self.at(self.t0 + 3601)
        self.tick()
        self.assertEqual(self.rec()["state"], "CAPPED")
        self.assertEqual(self.calls("resume"), [])  # the limit still holds

    def test_a_cap_during_the_limit_still_resumes_the_paused_nodes_and_starts_nothing(self):
        self.cap = 2
        self.capped_at_limit()
        tc.update("camp-1", lambda r: r.update(cap=3))  # room for C: only the cap holds it
        self.reset()
        self.assertEqual(self.keys("resume"), ["A", "B"])
        self.assertEqual((self.rec()["state"], self.st("A"), self.started()), ("CAPPED", "RUNNING", ["A", "B"]))

    def test_your_pause_of_the_campaign_between_two_resumes_stops_the_rest(self):
        self.cap = 2
        self.capped_at_limit()
        real = tc.fleet

        def pause_after_a_resume(*args, **kw):
            got = real(*args, **kw)
            if args[0] == "resume":
                self.run_main("pause", "camp-1")
            return got

        with mock.patch.object(tc, "fleet", pause_after_a_resume):
            self.reset()
        self.assertEqual((self.rec()["state"], self.keys("resume"), self.st("B")), ("PAUSED", ["A"], "PAUSED"))

    def planned(self, others=("B",)):
        """A limit with plan node P at work: its pause is pending, then its plan is written."""
        self.usage(50)
        self.campaign(self.plan([node("P", flow="plan")] + [node(x) for x in others]), max_weight=12)
        self.tick()
        self.limit()
        d = str(self.repo / ".tempo" / "P")
        self.fleet_set("P", status="WAITING", task_dir=d,
                       task_state={"status": "WAITING-ON-JORGE", "stage": "PLANNED", "waiting": "plan.md"},
                       waiting_line=f"TEMPO WAITING: P PLANNED {d}/plan.md")

    def worker(self, key):
        r = self.fleet_state()["records"][key]
        return r["status"], (r.get("pause") or {}).get("by")

    def done_with_a_pause_left(self):
        """P is DONE and fleet refused to withdraw its pause, which then works again."""
        self.planned()
        self.fleet_conf(resume_fails=True)
        self.tick()
        self.assertEqual((self.st("P"), self.worker("P")), ("DONE", ("WAITING", "campaign:camp-1")))
        self.fleet_conf(resume_fails=False)

    def test_a_plan_finished_before_its_worker_parked_loses_the_pause(self):
        self.planned()
        self.tick()
        self.assertEqual((self.rec()["state"], self.st("P")), ("LIMIT", "DONE"))
        self.assertEqual(self.worker("P"), ("WAITING", None))
        self.tick()
        self.assertEqual(self.keys("resume"), ["P"])

    def test_the_last_plan_node_loses_the_pause_as_the_campaign_ends(self):
        self.planned(others=())
        self.tick()
        self.assertEqual((self.rec()["state"], self.worker("P")), ("DONE", ("WAITING", None)))

    def test_a_campaign_that_ends_with_a_pause_it_could_not_withdraw_names_the_command(self):
        self.planned(others=())
        self.fleet_conf(resume_fails=True)
        self.tick()
        self.assertEqual(self.rec()["state"], "DONE")
        self.assertIn("tempo_fleet.py resume P", tc.log_path("camp-1").read_text())

    def test_your_pause_on_a_finished_plan_node_stays(self):
        self.planned()
        self.fleet_set("P", pause={"at": 2, "by": "you"})
        self.tick()
        self.run_main("stop", "camp-1", "--keep-workers")
        self.assertEqual((self.st("P"), self.worker("P")), ("DONE", ("WAITING", "you")))
        self.assertNotIn("P", self.keys("resume"))

    def test_stop_withdraws_the_pause_left_on_a_finished_plan_node(self):
        for flags in ((), ("--keep-workers",)):
            self.done_with_a_pause_left()
            self.run_main("stop", "camp-1", *flags)
            self.assertEqual(self.worker("P"), ("WAITING", None), flags)
            self.setUp()

    def test_a_replan_that_removes_a_finished_plan_node_withdraws_its_pause(self):
        self.done_with_a_pause_left()
        f = self.write_plan(self.plan([node("B")]), "new.json")
        self.run_main("replan", "camp-1", f)
        self.assertEqual((sorted(self.rec()["nodes"]), self.worker("P")), (["B"], ("WAITING", None)))

    def test_a_refused_withdrawal_on_a_plan_node_needs_you_and_resume_works(self):
        self.planned()
        self.fleet_conf(resume_fails=True)
        for _ in range(5):
            self.tick()
            self.at(self.clock + tc.LIMIT_RETRY_S + 1)
        self.assertEqual(self.keys("resume").count("P"), tc.LIMIT_REFUSALS)
        self.assertEqual([n["node"] for n in self.needs()], ["P"])
        self.fleet_conf(resume_fails=False)
        self.run_main("resume", "camp-1", "P")
        self.assertEqual(self.worker("P"), ("WAITING", None))

    def test_stop_keep_workers_withdraws_the_campaigns_pauses(self):
        self.running()
        self.limit()
        self.paused("A")
        self.fleet_set("B", pause={"at": 2, "by": "you"})
        self.run_main("stop", "camp-1", "--keep-workers")
        self.assertEqual(self.keys("resume"), ["A"])

    def test_stop_keep_workers_warns_when_a_resume_fails(self):
        self.running()
        self.limit()
        self.fleet_conf(resume_fails=True)
        out = self.run_main("stop", "camp-1", "--keep-workers")
        self.assertIn("WARN: A:", out)
        self.assertIn("tempo_fleet.py resume A", out)


class Durability(Base):
    def test_a_crash_and_repair_never_start_a_node_twice(self):
        self.campaign(self.plan([node("A"), node("B"), node("C")]))
        t0 = self.clock
        r = self.rec()
        # the dead supervisor had claimed A and B (STARTING, written before any fleet call): A's fleet start went
        # through, B's never ran
        for k in ("A", "B"):
            r["nodes"][k].update(status="STARTING", started_at=t0, reason="starting")
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        r["supervisor_pid"] = dead.pid
        tc._save(r)
        self.fleet_set("A", status="RUNNING", created=t0 + 1)
        mem = {}
        self.assertEqual(tc.watch_step(mem, 0)[0][-1],
                         "CAMPAIGN: camp-1 ORPHANED 0/3 its supervisor died; its workers keep running: repair camp-1")
        self.assertIn("CAMPAIGN: camp-1 RUNNING supervisor 4242", self.run_main("repair", "camp-1"))
        self.at(t0 + 30)
        self.tick()
        self.assertEqual((self.st("A"), self.st("B")), ("RUNNING", "STARTING"))  # A adopted, B not yet lost
        self.assertEqual(self.rec()["nodes"]["A"]["fleet_created"], t0 + 1)
        self.assertEqual(self.started(), ["C"])
        self.at(t0 + tc.START_LOST_S + 1)
        self.tick()  # B's start was lost: READY, started once
        self.assertEqual(self.started(), ["C", "B"])
        self.tick()
        self.assertEqual(self.started(), ["C", "B"])

    def test_after_the_machine_slept_hold_timers_start_over(self):
        self.set_machine(free_pct=5)
        self.campaign(self.plan([node("A", lane="S")]), hold_max_minutes=30)
        t0 = self.clock
        self.tick()
        self.slept += 2 * 3600  # asleep two hours: the wall clock ran on, the monotonic one did not
        self.at(t0 + 2 * 3600)
        self.tick()
        self.assertEqual(self.started(), [])  # the hold did not last two hours awake
        self.at(t0 + 2 * 3600 + 31 * 60)
        self.tick()
        self.assertEqual(self.started(), ["A"])

    def test_after_a_sleep_past_the_reset_the_limit_is_read_from_the_wall_clock(self):
        import tempo_usage
        tempo_usage.store({"five_hour": {"used_pct": 99, "resets_at": self.clock + 3600}}, self.clock, "statusline")
        self.campaign(self.plan([node("A")]))
        self.assertEqual(self.tick(), 0.2)
        self.assertEqual(self.rec()["state"], "LIMIT")
        self.slept += 5 * 3600
        self.at(self.clock + 5 * 3600)
        self.tick()
        self.assertEqual((self.rec()["state"], self.started()), ("RUNNING", ["A"]))

    def test_the_supervisor_sleeps_until_the_reset_not_a_poll_more(self):
        import tempo_usage
        os.environ["TEMPO_CAMPAIGN_POLL"] = "60"
        tempo_usage.store({"five_hour": {"used_pct": 99, "resets_at": self.clock + 30}}, self.clock, "statusline")
        self.campaign(self.plan([node("A")]))
        self.assertEqual(self.tick(), 31)


class Replan(Base):
    def setUp(self):
        super().setUp()
        self.campaign(self.plan([node("A"), node("B"), node("C")], [edge("A", "B")]), max_weight=2)
        self.tick()  # A runs

    def new(self, nodes, edges, **kw):
        return self.write_plan(self.plan(nodes, edges, **kw), "new.json")

    def test_dry_run_prints_the_diff_and_changes_nothing(self):
        f = self.new([node("A", priority=2), node("B", lane="L"), node("D")], [edge("A", "B", "stack"),
                                                                               edge("D", "B")])
        out = self.run_main("replan", "camp-1", f, "--dry-run")
        lines = out.splitlines()
        for want in ("+ node D", "- node C", "~ node A: priority 0>2", "~ node B: lane M>L",
                     "~ edge A > B after-pr>stack", "+ edge D > B (after-pr)", "REPLAN: dry run, nothing changed"):
            self.assertIn(want, lines)
        self.assertEqual(sorted(self.rec()["nodes"]), ["A", "B", "C"])

    def test_apply_keeps_the_old_plan_and_adds_nodes(self):
        f = self.new([node("A"), node("B"), node("D")], [edge("A", "B"), edge("A", "D")])
        out = self.run_main("replan", "camp-1", f)
        self.assertIn("REPLAN: applied +2 -1 ~0", out)
        d = self.repo / ".tempo" / "campaigns" / "camp-1"
        self.assertEqual([n["id"] for n in json.loads((d / "plan.1.json").read_text())["nodes"]], ["A", "B", "C"])
        self.assertEqual([n["id"] for n in json.loads((d / "plan.json").read_text())["nodes"]], ["A", "B", "D"])
        self.assertIn("**D**", (d / "plan.md").read_text())
        self.assertEqual(self.st("D"), "PENDING")
        self.assertNotIn("C", self.rec()["nodes"])
        self.tick()
        self.assertEqual(self.rec()["nodes"]["D"]["reason"], "after-pr A: no PR yet (RUNNING)")

    def test_a_started_node_keeps_its_lane_request_and_incoming_edges(self):
        self.run_main("replan", "camp-1", self.new([node("A", lane="L"), node("B"), node("C")], [edge("A", "B")]),
                      code=1)
        out = self.run_main("replan", "camp-1", self.new([node("A", request="other"), node("B"), node("C")],
                                                         [edge("A", "B")]), code=1)
        self.assertIn("A has started; its request cannot change", out)
        out = self.run_main("replan", "camp-1", self.new([node("A"), node("B"), node("C")],
                                                         [edge("A", "B"), edge("C", "A")]), code=1)
        self.assertIn("incoming edges", out)
        self.run_main("replan", "camp-1", self.new([node("A", priority=9), node("B"), node("C")],
                                                   [edge("A", "B", "stack")]))  # priority and outgoing: fine

    def test_removing_a_live_node_needs_stop(self):
        f = self.new([node("B"), node("C")], [])
        self.assertIn("A is live; replan with --stop", self.run_main("replan", "camp-1", f, code=1))
        self.run_main("replan", "camp-1", f, "--stop")
        self.assertEqual(self.calls("stop"), [["stop", "A"]])
        self.assertEqual(sorted(self.rec()["nodes"]), ["B", "C"])

    def test_a_node_started_during_the_replan_is_judged_again(self):
        self.assertEqual(self.st("C"), "READY")  # waits for weight
        real = tc.analyze

        def analyze(plan, settings):  # the replan's last step before it applies: the supervisor starts C now
            if calls.append(1) or len(calls) == 2:
                tc.update("camp-1", lambda r: r["nodes"]["C"].update(status="STARTING", started_at=self.clock))
            return real(plan, settings)
        for nodes, want in (([node("A"), node("B")], "C is live; replan with --stop"),
                            ([node("A"), node("B"), node("C", request="other")], "C has started; its request")):
            tc.update("camp-1", lambda r: r["nodes"]["C"].update(status="READY", started_at=None))
            calls = []
            with mock.patch.object(tc, "analyze", analyze):
                out = self.run_main("replan", "camp-1", self.new(nodes, [edge("A", "B")]), code=1)
            self.assertIn(want, out)
            self.assertIn("nothing was applied", out)
            self.assertIn("C", self.rec()["nodes"])
            self.assertEqual(self.rec()["plan"]["nodes"][2]["request"], "C do the thing")
            self.assertFalse((self.repo / ".tempo" / "campaigns" / "camp-1" / "plan.1.json").exists())

    def test_a_failed_stop_applies_nothing(self):
        real = tc.fleet

        def fleet(*args, **kw):
            if args[0] == "stop":
                return subprocess.CompletedProcess(args, 1, "", "tempo_fleet: stop timed out")
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", fleet):
            out = self.run_main("replan", "camp-1", self.new([node("B"), node("C")], []), "--stop", code=1)
        self.assertIn("A: fleet stop failed (tempo_fleet: stop timed out); nothing was applied", out)
        r = self.rec()
        self.assertEqual((sorted(r["nodes"]), r["nodes"]["A"]["status"]), (["A", "B", "C"], "STARTING"))
        self.assertFalse(r.get("replanning"))
        self.assertFalse((self.repo / ".tempo" / "campaigns" / "camp-1" / "plan.1.json").exists())

    def test_no_node_starts_while_the_replan_stops_a_worker(self):
        real = tc.fleet

        def fleet(*args, **kw):
            r = real(*args, **kw)
            if args[0] == "stop":
                self.tick()  # the supervisor's tick lands as A stops: A's weight is free, C is READY
            return r
        with mock.patch.object(tc, "fleet", fleet):
            out = self.run_main("replan", "camp-1", self.new([node("B"), node("C", request="C, replanned")], []),
                                "--stop")
        self.assertIn("REPLAN: applied", out)
        self.assertEqual(self.started(), ["A"])  # C waited: it never started with its old request
        self.assertFalse(self.rec().get("replanning"))
        self.tick()
        self.assertTrue(self.started()[1:])
        self.assertTrue(all("replanned" in c[-1] for c in self.calls("start")[1:] if c[1] == "C"))

    def test_the_new_plan_keeps_its_id_and_has_no_errors(self):
        self.run_main("replan", "camp-1", self.new([node("A")], [], id="other"), code=1)
        out = self.run_main("replan", "camp-1", self.new([node("A"), node("B")], [edge("A", "B"), edge("B", "A")]),
                            code=1)
        self.assertIn("ERROR: cycle", out)


class Body(Base):
    def test_status_body_shape(self):
        plan = self.plan([node("A"), node("B"), node("C", flow="plan")], [edge("A", "B"), edge("C", "B")])
        self.campaign(plan)
        self.tick()
        self.fleet_set("A", status="WAITING", task_state={"status": "WAITING-ON-JORGE", "stage": "SPEC",
                                                          "waiting": "esc-1.md"},
                       waiting_line="TEMPO WAITING: A SPEC /r/.tempo/A/esc-1.md")
        self.tick()
        body = tc.status_body()
        self.assertEqual(sorted(body), ["at", "campaigns", "version"])
        c = body["campaigns"][0]
        self.assertEqual(sorted(c), sorted([
            "id", "title", "repo", "plan", "plan_md", "summary", "state", "reason", "hold", "started", "ended",
            "elapsed_hours", "counts", "progress", "weight", "fleet", "usd", "caps", "eta", "eta_hours",
            "critical_path", "waves", "needs_you", "limit", "usage"]))
        self.assertIsNone(c["limit"])
        self.assertEqual(c["usage"], {"state": "none", "age_s": None, "one_at_a_time": False, "five_hour": None,
                                      "seven_day": None})
        self.assertEqual(sorted(c["counts"]), sorted(["total", "done", "running", "waiting", "needs_you", "pending",
                                                      "ready", "failed", "blocked_by", "skipped"]))
        self.assertEqual(c["counts"]["waiting"], 1)
        self.assertEqual(c["counts"]["running"], 1)
        self.assertEqual(c["weight"], {"used": 4, "max": 6})
        self.assertIsNone(c["usd"])
        self.assertEqual([[x["id"] for x in w] for w in c["waves"]], [["A", "C"], ["B"]])
        a = c["waves"][0][0]
        self.assertEqual(sorted(a), sorted([
            "id", "key", "ticket", "title", "flow", "lane", "heavy", "weight", "wave", "status", "reason", "waits_on",
            "blocked_by", "retries", "task", "task_dir", "stage", "prs", "question", "started", "ended", "minutes",
            "usd", "estimate_hours", "on_critical_path"]))
        self.assertEqual(a["question"], "/r/.tempo/A/esc-1.md")
        b = c["waves"][1][0]
        self.assertEqual([w["id"] for w in b["waits_on"]], ["A", "C"])
        self.assertFalse(b["waits_on"][0]["met"])
        need = c["needs_you"][0]
        self.assertEqual(need, {"node": "A", "key": "A", "kind": "question", "text": "A waits at SPEC",
                                "question": "/r/.tempo/A/esc-1.md", "pr": None,
                                "actions": [{"label": "Answer", "fill": "/tempo:campaign answer camp-1 A "}]})
        self.assertEqual(tc.status_body("camp-1")["campaigns"][0]["id"], "camp-1")
        self.assertEqual(tc.status_body("nope")["campaigns"], [])

    def test_needs_are_ordered_and_carry_their_actions(self):
        self.campaign(self.plan([node(x) for x in "ABCDEF"] + [node("G")], [edge("F", "G", "after-merge")]),
                      retries=0)
        r = self.rec()
        u = "https://github.com/o/r/pull/9"
        r["nodes"]["A"].update(status="STALLED", reason="quiet")
        r["nodes"]["B"].update(status="BLOCKED")
        r["nodes"]["C"].update(status="FAILED", reason="boom")
        r["nodes"]["D"].update(status="WAITING", wait_kind="gate-pr", question="/r/pr.md")
        closed = {"url": "https://github.com/o/r/pull/8", "state": "CLOSED", "ci": "-"}
        r["nodes"]["E"].update(status="DONE", prs=[closed])
        r["nodes"]["F"].update(status="WAITING", wait_kind="merge", prs=[{"url": u, "state": "OPEN", "ci": "green"}])
        tc._save(r)
        c = tc.status_body()["campaigns"][0]
        got = [(n["kind"], n["node"]) for n in c["needs_you"]]
        self.assertEqual(got, [("gate-pr", "D"), ("blocked", "B"), ("stalled", "A"), ("failed", "C"),
                               ("closed-pr", "E"), ("merge", "F")])
        acts = {n["kind"]: n["actions"] for n in c["needs_you"]}
        self.assertEqual(acts["blocked"], [{"label": "Resume", "fill": "/tempo:campaign resume camp-1 B "}])
        self.assertEqual(acts["failed"], [{"label": "Retry", "fill": "/tempo:campaign retry camp-1 C"},
                                          {"label": "Skip", "fill": "/tempo:campaign skip camp-1 C"}])
        self.assertEqual(acts["merge"], [{"label": "Resume", "fill": "/tempo:campaign resume camp-1 F"}])
        self.assertEqual(c["needs_you"][-1]["pr"], u)
        self.assertEqual(tc.watch_step({}, 0)[0][-2:], [f"NEEDS YOU: camp-1 merge: F {u} (resume it once merged)",
                                                        f"NEEDS YOU: camp-1 closed-pr: E {closed['url']}"])

    def test_a_closed_pr_of_a_live_node_offers_only_a_skip_that_stops_it(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        r = self.rec()
        u = "https://github.com/o/r/pull/3"
        r["nodes"]["A"].update(status="WAITING", wait_kind="gate-pr", question="/r/pr.md",
                               prs=[{"url": u, "state": "CLOSED", "ci": "-"}])
        tc._save(r)
        needs = tc.status_body()["campaigns"][0]["needs_you"]
        self.assertEqual([(x["kind"], x["actions"]) for x in needs],
                         [("gate-pr", [{"label": "Answer", "fill": "/tempo:campaign answer camp-1 A "}]),
                          ("closed-pr", [{"label": "Skip", "fill": "/tempo:campaign skip camp-1 A --stop"}])])
        out = self.run_main("skip", "camp-1", "A", "--stop")  # no fleet record in this test: nothing to stop
        self.assertIn("STOP: A has no worker of this campaign in the fleet", out)
        self.assertEqual((self.calls("stop"), self.st("A")), ([], "SKIPPED"))

    def test_a_merge_need_only_for_a_green_pr_of_a_finished_node(self):
        self.campaign(self.plan([node("A"), node("C")], [edge("A", "C", "after-merge")]))
        u = "https://github.com/o/r/pull/12"

        def needs(status, ci, **kw):
            r = self.rec()
            r["nodes"]["A"].update(status=status, prs=[{"url": u, "state": "OPEN", "ci": ci}], **kw)
            tc._save(r)
            return [(x["kind"], x["node"], x["actions"]) for x in tc.status_body()["campaigns"][0]["needs_you"]]
        self.assertEqual(needs("CI-WAIT", "pending"), [])  # its CI runs
        self.assertEqual(needs("DONE", "red"), [])
        self.assertEqual(needs("RUNNING", "green"), [])  # still at work
        self.assertEqual(needs("DONE", "green"), [("merge", "A", [])])  # the supervisor sees the merge
        self.assertEqual(needs("CI-WAIT", "green", wait_kind="merge"), [("merge", "A", [])])  # fleet watches it

    def test_cost_falls_back_to_the_worker_cost_file(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        for sid, usd in (("s1", 0.5), ("s2", 0.75)):
            self.note_cost("A", sid, usd)
        self.tick()
        out = self.run_main("status", "camp-1").splitlines()
        self.assertIn("  $1.25  ", out[0])  # the campaign line's total
        self.assertEqual(out[1], "  A  RUNNING  w2  wave 0  A  $1.25  -  ci -")
        self.fleet_set("A", runs=[{"start": 1, "usd": 3.0}])  # the runs win when they report
        self.tick()
        self.assertEqual(self.run_main("status", "camp-1").splitlines()[1], "  A  RUNNING  w2  wave 0  A  $3.00  -  ci -")

    def test_cost_file_is_cleared_on_a_fresh_start(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.note_cost("A", "s1", 1.5)
        self.fleet_set("A", status="FAILED")
        self.fleet_conf(resume_fails=True)
        self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["usd_prior"], n["retries"]), (1.5, 1))  # the sum is taken before the file goes
        self.assertIsNone(tc.tempo_usage.worker_usd("A"))

    def test_a_fresh_start_keeps_the_cost_file_of_a_worker_that_is_not_the_nodes(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="ABORTED"))
        self.fleet_set("A", status="RUNNING")  # the key was reused by a worker started by hand
        self.note_cost("A", "s9", 2.0)
        with mock.patch.object(tc, "ours", lambda n, r: False):
            self.assertEqual(tc.run_again("camp-1", "A", "retry"), "READY")
        self.assertEqual(tc.tempo_usage.worker_usd("A"), 2.0)

    def note_cost(self, key, sid, usd):
        with mock.patch.dict(os.environ, {"TEMPO_FLEET": key}):
            tc.tempo_usage.note_worker_usd({"session_id": sid, "cost": {"total_cost_usd": usd}})

    def test_node_row_shows_the_cost(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_set("A", runs=[{"start": 1, "usd": 1.25}])
        self.tick()
        out = self.run_main("status", "camp-1").splitlines()
        self.assertEqual(out[1], "  A  RUNNING  w2  wave 0  A  $1.25  -  ci -")

    def test_node_row_shows_the_pr_state(self):
        base = {"id": "A", "status": "DONE", "weight": 2, "wave": 0, "key": "A", "reason": "", "usd": None}
        url = "https://github.com/o/r/pull/9"

        def row(prs, **kw):
            return tc.node_line({**base, "prs": prs, **kw})
        self.assertEqual(row([{"url": url, "state": "MERGED", "ci": "-"}]),
                         f"  A  DONE  w2  wave 0  A  $-  {url}  ci merged")
        self.assertEqual(row([{"url": url, "state": "CLOSED", "ci": "red"}]),
                         f"  A  DONE  w2  wave 0  A  $-  {url}  ci closed")
        for ci in ("green", "pending", "red", "none", "?"):
            self.assertEqual(row([{"url": url, "state": "OPEN", "ci": ci}], usd=0.5),
                             f"  A  DONE  w2  wave 0  A  $0.50  {url}  ci {ci}")
        self.assertEqual(row([]), "  A  DONE  w2  wave 0  A  $-  -  ci -")

    def test_text_status(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        self.tick()
        self.tick()
        out = self.run_main("status", "camp-1").splitlines()
        self.assertTrue(out[0].startswith("CAMPAIGN: camp-1  RUNNING  0/2 done  1 running  0 need you  w2/6  $-  "),
                        out)
        self.assertIn("ETA ", out[0])
        self.assertEqual(out[1], "  A  RUNNING  w2  wave 0  A  $-  -  ci -")
        self.assertEqual(out[2], "  B  PENDING  w2  wave 1  B  $-  -  ci -  after-pr A: no PR yet (RUNNING)")
        self.assertEqual(len(out), 3)  # no need: no NEED line
        self.fleet_set("A", status="WAITING", task_state={"status": "WAITING-ON-JORGE", "stage": "SPEC",
                                                          "waiting": "esc-1.md"},
                       waiting_line="TEMPO WAITING: A SPEC /r/.tempo/A/esc-1.md")
        self.tick()
        out = self.run_main("status", "camp-1").splitlines()
        self.assertEqual(out[-1], "  NEED: question  A waits at SPEC  question /r/.tempo/A/esc-1.md")
        self.assertEqual(len(self.run_main("status").splitlines()), 1)
        state_seed.drop_record("campaign", cache=self.tmp / "cache")
        self.assertEqual(self.run_main("status").strip(), "CAMPAIGN: none")

    def test_status_eta_is_not_the_start_time_when_the_critical_path_spans_days(self):
        # GitHub issue #214: the plan's shape (estimate_hours 18, 24, 6, 14, 10, 6, weight null, 3 waves); the
        # critical path A > B > C is 48 h. Two nodes run since the start; status is read 85 minutes later.
        est = {"A": 18, "B": 24, "C": 6, "D": 14, "E": 10, "F": 6}
        plan = self.plan([node(i, estimate_hours=h) for i, h in est.items()],
                         [edge("A", "B"), edge("B", "C"), edge("D", "E"), edge("E", "F")])
        self.campaign(plan)
        start = self.clock
        r = self.rec()
        r["started"] = start
        for i in ("A", "D"):
            r["nodes"][i].update(status="RUNNING", started_at=start)
        tc._save(r)
        self.at(start + 85 * 60)
        c = tc.status_body("camp-1")["campaigns"][0]
        self.assertGreaterEqual(c["eta"], start + 48 * 3600 - 60)  # the value: start plus the remaining path
        line = self.run_main("status", "camp-1").splitlines()[0]
        shown = re.search(r"  ETA (\S+(?: \S+)*)(?:  |$)", line).group(1)
        self.assertNotEqual(shown, tc.hhmm(start),
                            f"the ETA, about 48 h ahead, prints as the start time: it reads as already past: {line}")
        self.assertIsNone(re.fullmatch(r"\d\d:\d\d", shown),
                          f"an ETA on a later day prints as a bare HH:MM, with no day: {line}")

    def test_an_ended_campaign_is_listed_for_hours(self):
        self.campaign(self.plan([node("A")]))
        r = self.rec()
        r.update(state="DONE", ended=self.clock - 3 * 3600)
        tc._save(r)
        self.assertEqual(len(tc.status_body(hours=24)["campaigns"]), 1)
        self.assertEqual(len(tc.status_body(hours=2)["campaigns"]), 0)
        self.assertEqual(len(tc.status_body(hours=0)["campaigns"]), 1)  # 0: all, as /api/tasks?hours=0

    def test_orphaned_is_shown_never_stored(self):
        self.campaign(self.plan([node("A")]))
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        r = self.rec()
        r["supervisor_pid"] = dead.pid
        tc._save(r)
        c = tc.status_body()["campaigns"][0]
        self.assertEqual(c["state"], "ORPHANED")
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual(c["needs_you"][-1]["kind"], "campaign-orphaned")
        self.assertEqual(c["needs_you"][-1]["actions"], [{"label": "Repair", "fill": "/tempo:campaign repair camp-1"}])


class NoTaskFolderFailure(Base):
    """#281: a worker that failed with no task folder is offered retry and skip, never retried by the campaign."""

    REASON = "run ended with no task folder: the session ended: hc attach t1"

    def failed_a(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        self.tick()
        self.fleet_set("A", status="FAILED", reason=self.REASON)
        self.tick()
        self.tick()

    def needs(self):
        return tc.status_body()["campaigns"][0]["needs_you"]

    def test_the_reason_is_fleets(self):
        import tempo_fleet
        self.assertEqual(tc.NO_FOLDER, tempo_fleet.NO_FOLDER)

    def test_it_is_final_at_once_with_retry_and_skip_and_no_automatic_retry(self):
        self.failed_a()
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual((self.st("A"), self.st("B")), ("FAILED", "BLOCKED-BY"))
        need = self.needs()[0]
        self.assertEqual(need["kind"], "failed")
        self.assertEqual([x["label"] for x in need["actions"]], ["Retry", "Skip"])

    def test_a_queued_resume_keeps_it_from_being_final(self):
        rec = {"settings": {"retries": 1}}
        n = {"status": "FAILED", "reason": self.REASON, "retries": 0}
        self.assertEqual((tc.failed_final(rec, n), tc.retry_due(rec, n)), (True, False))
        n["queued_resume"] = {"words": "x"}
        self.assertEqual((tc.failed_final(rec, n), tc.retry_due(rec, n)), (False, False))

    def test_retry_resumes_it_through_admission(self):
        self.failed_a()
        self.run_main("retry", "camp-1", "A")
        self.tick()
        self.assertEqual(len(self.calls("resume")), 1)
        self.assertNotEqual(self.st("A"), "FAILED")

    # ---- a refused retry never starts a second session

    def assert_not_sent(self):
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["reason"]), ("FAILED", self.REASON))
        self.assertEqual((n["retry_moves"], n["retry_queued"], n["retry_reason"]), (None, None, None))
        self.assertTrue(n["ended_at"])
        self.assertEqual(n["resume_note"], f"{self.REASON}; your retry was not sent: tempo_fleet: A cannot be resumed. "
                                           f"Answer the dialog or run /tempo:fleet stop A, then retry")
        self.assertEqual(self.started(), ["A"])
        need = self.needs()[0]
        self.assertEqual((need["kind"], [x["label"] for x in need["actions"]]), ("failed", ["Retry", "Skip"]))
        self.assertEqual(need["text"], f"A FAILED: {n['resume_note']}")
        sent = len(self.calls("resume"))
        self.tick()
        self.assertEqual((len(self.calls("resume")), self.started(), self.st("B")), (sent, ["A"], "BLOCKED-BY"))

    def test_a_refused_retry_of_a_worker_with_no_task_folder_starts_nothing(self):
        for how in ("--now", "queued"):
            with self.subTest(how):
                shutil.rmtree(self.tmp / "cache", True)
                self.state_file.unlink(missing_ok=True)
                Path(str(self.state_file) + ".calls").unlink(missing_ok=True)
                self.failed_a()
                self.fleet_conf(resume_fails=True)
                if how == "--now":
                    out = self.run_main("retry", "camp-1", "A", "--now", code=1)
                    self.assertIn("your retry was not sent: tempo_fleet: A cannot be resumed", out)
                else:
                    self.assertIn("NODE: camp-1/A READY", self.run_main("retry", "camp-1", "A"))
                    self.tick()
                self.tick()
                self.assert_not_sent()

    def test_an_unconfirmed_retry_of_such_a_worker_ends_failed_and_is_not_queued_again(self):
        self.failed_a()
        real, lost = tc.fleet, []

        def never(*args, **kw):
            if args[0] == "resume":
                lost.append(1)
            if args[0] == "resume" or (lost and args[0] == "status"):
                return subprocess.CompletedProcess(args, 127, "", "timed out")
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", never):
            self.assertIn("could not be confirmed", self.run_main("retry", "camp-1", "A", "--now", code=1))
        self.assertEqual(self.st("A"), "STARTING")
        self.at(self.clock + tc.START_LOST_S + 1)
        self.tick()
        self.tick()
        n = self.rec()["nodes"]["A"]
        self.assertEqual((n["status"], n["reason"], n["retry_queued"]), ("FAILED", self.REASON, None))
        self.assertEqual((len(lost), self.calls("resume"), self.started()), (1, [], ["A"]))

    def test_a_refused_retry_of_such_a_worker_follows_a_record_that_moved_and_never_starts_over_a_gone_one(self):
        def ended_anew():
            self.fleet_set("A", status="RUNNING")
            self.fleet_set("A", status="FAILED")
        for how, change in (("running again", lambda: self.fleet_set("A", status="RUNNING")),
                            ("ended anew", ended_anew), ("gone", lambda: self.fleet_drop("A"))):
            with self.subTest(how):
                shutil.rmtree(self.tmp / "cache", True)
                self.state_file.unlink(missing_ok=True)
                Path(str(self.state_file) + ".calls").unlink(missing_ok=True)
                self.failed_a()
                self.fleet_conf(resume_fails=True)
                with self.inside(("resume",), change):
                    out = self.run_main("retry", "camp-1", "A", "--now", code=1 if how == "gone" else 0)
                n = self.rec()["nodes"]["A"]
                if how == "gone":
                    self.assertEqual((n["status"], n["reason"]), ("FAILED", self.REASON))
                else:
                    self.assertIn("NODE: camp-1/A STARTING fleet resumed it", out)
                    self.assertEqual((n["status"], n["retry_moves"]), ("STARTING", None))
                    self.tick()
                    self.assertEqual(self.st("A"), "RUNNING" if how == "running again" else "FAILED")
                self.assertEqual(self.started(), ["A"])

    def test_skip_marks_it_skipped_without_stop(self):
        self.failed_a()
        self.assertIn("SKIPPED", self.run_main("skip", "camp-1", "A"))
        self.assertEqual(self.st("A"), "SKIPPED")
        self.assertEqual(self.calls("stop"), [])

    def test_a_stalled_need_says_to_read_the_screen_first(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_set("A", status="STALLED", reason="quiet for 45 min")
        self.tick()
        need = self.needs()[0]
        self.assertEqual(need["kind"], "stalled")
        self.assertIn("quiet for 45 min; read the worker's screen first", need["text"])


class Docs(unittest.TestCase):
    def read(self, rel):
        return (PLUGIN / rel).read_text(encoding="utf-8")

    def step(self, n):
        lines = self.read("commands/campaign.md").splitlines()
        start = next(i for i, x in enumerate(lines) if x.startswith(f"{n}. "))
        end = next((i for i in range(start + 1, len(lines)) if lines[i][:3].strip().rstrip(".").isdigit()
                    and lines[i][0].isdigit()), len(lines))
        return "\n".join(lines[start:end])

    def test_step_10_says_to_read_the_screen_of_a_stalled_node_first(self):
        lines = self.step(10).splitlines()
        for bullet in ("`NEEDS YOU: <ID> stalled:", "`NODE:` lines"):
            with self.subTest(bullet):
                line = next(x for x in lines if x.strip().startswith(f"- {bullet}"))
                self.assertIn("read the worker's screen first", line)
        node_line = next(x for x in lines if x.strip().startswith("- `NODE:` lines"))
        self.assertIn("run ended with no task folder", node_line)

    def test_step_10_names_the_monitor_ceiling(self):
        s = self.step(10)
        self.assertIn("30 minutes", s)
        self.assertIn("normal", s)

    def test_steps_3_and_7_fill_tracker_state(self):
        self.assertIn("tracker_state", self.step(3))
        self.assertIn("for each sub-task key whose ticket is not itself in the list, read its state with "
                      "`<cfg> ticket <KEY> --repo <repo>`", self.step(3))
        self.assertIn("the list carries sub-task keys only", self.step(3))
        self.assertIn("tracker_state", self.step(7))
        self.assertIn("WARN", self.step(8))

    def test_config_texts_say_hc_and_tmux_count_toward_max_usd(self):
        for rel in ("skills/config/SKILL.md", "skills/config/schema/tempo-config.schema.json",
                    "skills/config/defaults.yaml", "commands/init.md"):
            t = self.read(rel)
            self.assertNotIn("counts nothing", t, rel)
            self.assertNotIn("count as nothing", t, rel)
            self.assertNotIn("only headless runs report", t.lower(), rel)
            self.assertNotIn("headless runs only report", t.lower(), rel)
        self.assertIn("else the session cost its hc or tmux worker's status line keeps",
                      self.read("skills/config/SKILL.md"))
        self.assertIn("hc and tmux workers' status lines keep it", self.read("skills/config/defaults.yaml"))
        self.assertIn("hc and tmux workers' status lines keep it", self.read("commands/init.md"))
        self.assertIn("status line keeps", self.read("skills/config/schema/tempo-config.schema.json"))
        self.assertIn("`max_usd` cap counts hc and tmux workers", self.read("CHANGELOG.md"))

    def test_no_command_in_campaign_md_needs_python3_on_path(self):
        cmd = self.read("commands/campaign.md")
        orch = self.read("skills/orchestrator/SKILL.md")
        for name, rule, script in (("campaign", "0.23 Campaign", "tempo_campaign.py"),
                                   ("fleet", "0.22 Fleet", "tempo_fleet.py")):
            words = (f"`<{name}>` is `uv tool run --quiet python <orch>/scripts/{script}` when `uv` is on PATH, "
                     f"else `python3 <orch>/scripts/{script}` (with `python` in place of `python3` when `python3` is "
                     f"missing or is only the Microsoft Store alias)")
            with self.subTest(name):
                self.assertIn(words, cmd)
                self.assertIn(f"{rule} script: {words}", orch)

    def test_docs_state_that_a_resume_waits_for_room(self):
        for rel in ("docs/campaign.md", "docs/fleet.md", "commands/campaign.md"):
            self.assertIn("admission lets it", self.read(rel), rel)
        self.assertIn("admission lets it", tc.__doc__)

    def test_campaign_docs_name_the_new_cells(self):
        d = self.read("docs/campaign.md")
        self.assertIn("tracker_state", d)
        self.assertIn("ci merged", d)
        self.assertIn("tracker_state", tc.__doc__)
        self.assertIn("ci merged", tc.__doc__)


class Poll(Base):
    URL = "https://github.com/o/r/pull/9"

    def done_node(self, state, ci="green", **kw):
        self.campaign(self.plan([node("A", **kw), node("B")]))  # B keeps the campaign live
        self.tick()
        self.fleet_set("A", status="DONE", pr_status=[{"url": self.URL, "state": state, "ci": ci}])
        self.tick()
        self.assertEqual(self.st("A"), "DONE")

    def reads(self):
        return len([c for c in self.calls("status") if c[1] == "A"])

    def test_a_done_node_is_read_until_its_prs_are_settled(self):
        self.done_node("OPEN")
        self.assertEqual(self.rec()["nodes"]["A"]["prs"][0]["state"], "OPEN")
        self.fleet_set("A", pr_status=[{"url": self.URL, "state": "MERGED", "ci": "-"}])
        self.at(self.clock + 130)  # past pr_poll_seconds
        self.tick()
        self.assertEqual(self.rec()["nodes"]["A"]["prs"][0]["state"], "MERGED")
        self.assertTrue(self.run_main("status", "camp-1").splitlines()[1].endswith(f"{self.URL}  ci merged"))
        n = self.reads()
        self.at(self.clock + 400)
        self.tick()
        self.assertEqual(self.reads(), n)  # settled: no more reads
        self.fleet_set("A", pr_status=[{"url": self.URL, "state": "CLOSED", "ci": "-"}])
        self.tick()
        self.assertEqual(self.reads(), n)

    def test_a_done_node_read_closed_stops_being_read(self):
        self.done_node("OPEN")
        self.fleet_set("A", pr_status=[{"url": self.URL, "state": "CLOSED", "ci": "-"}])
        self.at(self.clock + 130)
        self.tick()
        self.assertTrue(self.run_main("status", "camp-1").splitlines()[1].endswith("ci closed"))
        n = self.reads()
        self.at(self.clock + 400)
        self.tick()
        self.assertEqual(self.reads(), n)

    def test_a_done_node_with_an_open_pr_waits_the_poll_interval(self):
        self.done_node("OPEN")
        n = self.reads()
        self.at(self.clock + 10)
        self.tick()
        self.assertEqual(self.reads(), n)  # not before pr_poll_seconds
        self.at(self.clock + 130)
        self.tick()
        self.assertGreater(self.reads(), n)

    def test_a_waited_on_done_node_is_read_after_its_pr_closed(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B", "after-merge")]))
        self.tick()
        self.fleet_set("A", status="DONE", pr_status=[{"url": self.URL, "state": "CLOSED", "ci": "-"}])
        self.tick()
        self.assertEqual((self.st("A"), self.st("B")), ("DONE", "PENDING"))
        n = self.reads()
        self.at(self.clock + 10)
        self.tick()
        self.assertEqual(self.reads(), n)  # waits the interval
        self.fleet_set("A", pr_status=[{"url": self.URL, "state": "MERGED", "ci": "-"}])  # reopened, then merged
        self.at(self.clock + 130)
        self.tick()
        self.assertGreater(self.reads(), n)
        self.assertIn(self.st("B"), ("READY", "STARTING", "RUNNING"))
        self.assertTrue(self.run_main("status", "camp-1").splitlines()[1].endswith("ci merged"))

    def test_a_done_node_with_a_closed_pr_and_no_waiting_dependent_is_not_read(self):
        self.done_node("CLOSED", ci="-")
        n = self.reads()
        self.at(self.clock + 400)
        self.tick()
        self.assertEqual(self.reads(), n)

    def test_a_merged_pr_and_a_plan_node_are_not_read(self):
        self.done_node("MERGED", ci="-")
        n = self.reads()
        self.at(self.clock + 400)
        self.tick()
        self.assertEqual(self.reads(), n)
        r = self.rec()
        self.assertFalse(tc.poll_due(r, "A", r["nodes"]["A"], self.clock + 4000))
        r["nodes"]["A"]["prs"] = [{"url": self.URL, "state": "OPEN", "ci": "green"}]
        r["plan"]["nodes"][0]["flow"] = "plan"
        self.assertFalse(tc.poll_due(r, "A", r["nodes"]["A"], self.clock + 4000))


class Supervisor(Base):
    def test_a_supervisor_that_dies_at_start_leaves_the_campaign_orphaned(self):
        self.campaign(self.plan([node("A")]))
        os.environ["TEMPO_CAMPAIGN_HANDSHAKE"] = "10"
        with mock.patch.object(tempo_os, "spawn", lambda argv, **kw: subprocess.Popen([PY, "-c", "pass"], **kw)):
            with self.assertRaises(RuntimeError):
                REAL_SPAWN("camp-1")
        c = tc.status_body()["campaigns"][0]
        self.assertEqual((c["state"], c["needs_you"][-1]["kind"]), ("ORPHANED", "campaign-orphaned"))
        self.assertIn("RUNNING resumed by you", self.run_main("resume", "camp-1"))  # a new supervisor (4242)


class Watcher(Base):
    # ---- a question the campaign session answers
    def test_memory_names_its_session(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "S1"}), \
                mock.patch.object(tc, "sleep", lambda s: None), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tc.watch(once=False, max_s=-1, cid="camp-1"), 0)
        w = tc.watch_file("camp-1")
        self.assertEqual(w["session"], "S1")
        self.assertNotIn("handed", w)

    def test_wait_that_printed_still_covers(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.tick()
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "S1"}), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tc.watch(once=True), 0)
        self.assertEqual(tc.watch_file()["handed"], self.clock)

    def queued_pick(self, before=None, by=("--by", "session")):
        """A draft PR's wait answered while its node has no room by weight; `before(d, st)` runs ahead of the answer."""
        self.cap = 5
        self.campaign(self.plan([node(x) for x in "ABC"]), max_weight=4)
        self.tick()
        self.wait_as("A", "gate-pr")
        self.tick()
        self.tick()
        d = self.repo / ".tempo" / "A"
        d.mkdir(parents=True, exist_ok=True)
        st = {"status": "WAITING-ON-JORGE", "stage": "GATE-PR", "waiting": "pr.md", "wait_seq": 1, "task": "A",
              "fleet": "A", "waiting_since": "2026-12-18 10:00"}
        state_seed.seed_task(d.parent, d.name, st)
        if before:
            before(d, st)
        self.run_main("answer", "camp-1", "A", *by, "--", "a")
        return d, st

    def test_queued_session_pick_cancels_the_emergency_receipt(self):
        import tempo_notify
        cancels = []

        def emergency_sent(d, st):
            def emergency(L):
                L.at_seq(st, 1)
                L.data["receipt"] = {"id": "rcQA", "seq": 1, "expire": None}

            tempo_notify.update_ledger(d, emergency)

        def cancel(notify, receipt):
            cancels.append(receipt)
            return {"ok": True, "final": True, "reason": ""}

        with mock.patch.dict(os.environ), mock.patch.object(tempo_notify.channels, "cancel_receipt", cancel), \
                mock.patch.object(tempo_notify, "settings_for", lambda repo: {"notify": {}, "error": None}):
            os.environ.pop("TEMPO_NOTIFY", None)
            self.queued_pick(before=emergency_sent, by=())
            self.assertEqual(cancels, [])
            self.run_main("answer", "camp-1", "A", "--by", "session", "--", "a")
            self.assertEqual(cancels, ["rcQA"])

    def poll_waiting(self):
        """A RUNNING node whose task waits on a question, and the spawns the next polls make."""
        import tempo_notify
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.tick()
        d = self.repo / ".tempo" / "A"
        d.mkdir(parents=True)
        state_seed.seed_task(d.parent, d.name, {"status": "WAITING-ON-JORGE", "stage": "BUILD", "waiting": "esc-1.md", "wait_seq": 1, "task": "A",
             "fleet": "A", "waiting_since": "2026-12-18 10:00"})
        r = self.rec()
        r["nodes"]["A"]["task_dir"] = str(d)
        tc._save(r)
        spawned = []
        for p in (mock.patch.dict(os.environ, {"TEMPO_NOTIFY_FILE": str(self.tmp / "notify.yaml")}),
                  mock.patch.dict(tempo_notify._SETTINGS, clear=True), mock.patch.dict(tempo_notify._GOOD, clear=True),
                  mock.patch.object(tempo_notify.tempo_os, "spawn", lambda args, **kw: spawned.append(args))):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("TEMPO_NOTIFY", None)
        return d, spawned

    def test_poll_starts_a_missing_hold_timer(self):
        d, spawned = self.poll_waiting()
        self.step({})
        self.assertEqual([a[2:] for a in spawned], [["hold", str(d), "--seq", "1"]])

    def test_a_failed_read_at_a_poll_keeps_the_last_settings(self):
        import tempo_notify
        _, spawned = self.poll_waiting()
        (self.repo / ".tempo" / "config.yaml").write_text(
            "version: 1\nnotify:\n  kinds: {question: {alert: false}}\n")
        self.step({})
        with mock.patch.object(tempo_notify.tempo_procs, "cfg", side_effect=RuntimeError("config does not parse")):
            self.step({})
        self.assertEqual(spawned, [])

    def test_a_changed_setting_counts_at_the_next_poll(self):
        _, spawned = self.poll_waiting()
        for alert, timers in (("false", 0), ("true", 1), ("false", 1)):
            (self.repo / ".tempo" / "config.yaml").write_text(
                f"version: 1\nnotify:\n  kinds: {{question: {{alert: {alert}}}}}\n")
            self.step({})
            self.assertEqual(len(spawned), timers, f"alert {alert}")

    def test_queued_session_pick_silences_the_wait(self):
        import tempo_notify
        d, st = self.queued_pick()
        q = self.rec()["nodes"]["A"]["queued_resume"]
        self.assertEqual((q["sent_at"], q["waits"]), (None, [[str(d), 1]]))
        self.assertTrue(tempo_notify.held(d, st, {"session_hold_minutes": 10}, tempo_notify.clock()))

    def test_a_dropped_queued_pick_ends_the_silence(self):
        import tempo_notify
        d, st = self.queued_pick()
        self.fleet_drop("A")
        self.tick()
        self.assertIsNone(self.rec()["nodes"]["A"]["queued_resume"])
        self.assertFalse(tempo_notify.held(d, st, {"session_hold_minutes": 10}, tempo_notify.clock()))

    def step(self, mem, since=0):
        return tc.watch_step(mem, since)[0]

    def test_lines_digest_and_nothing_twice(self):
        self.campaign(self.plan([node("A"), node("B"), node("C")], [edge("A", "C", "after-merge")]))
        mem = {}
        self.assertEqual(self.step(mem), [])
        self.tick()
        self.tick()
        self.assertEqual(self.step(mem), ["NODE: camp-1/A RUNNING A", "NODE: camp-1/B RUNNING B"])
        self.assertEqual(self.step(mem), [])
        for k, q in (("A", "/r/a.md"), ("B", "/r/b.md")):
            self.fleet_set(k, status="WAITING", task_state={"status": "WAITING-ON-JORGE", "stage": "SPEC",
                                                            "waiting": "x.md"},
                           waiting_line=f"TEMPO WAITING: {k} SPEC {q}")
        self.tick()
        self.assertEqual(self.step(mem), ["NEEDS YOU: camp-1 2 new: A /r/a.md; B /r/b.md"])
        self.assertEqual(self.step(mem), [])
        self.fleet_set("B", status="RUNNING")
        self.tick()
        self.assertEqual(self.step(mem), [])  # B ran before: no second RUNNING line
        self.fleet_set("B", status="WAITING")  # the same file asked again after an answer
        self.tick()
        self.assertEqual(self.step(mem), ["NEEDS YOU: camp-1 1 new: B /r/b.md"])
        u = "https://github.com/o/r/pull/4"
        self.fleet_set("A", status="DONE", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}],
                       waiting_line=None, task_state=None)
        self.tick()
        self.assertEqual(self.step(mem), ["NODE: camp-1/A DONE A", f"  PR: {u}  state OPEN  ci green",
                                          f"NEEDS YOU: camp-1 merge: A {u}"])

    def test_the_pr_line_shows_a_conflict_and_a_changes_request(self):
        # #239: step 12 forbids the session its own gh look, so the `  PR:` line must carry what blocks the merge.
        # The node's pr_status is what the fleet's own look gives for the PR (gh answering only the fields asked for).
        import tempo_ci
        import tempo_fleet
        u = "https://github.com/o/r/pull/4"
        view = {"state": "OPEN", "url": u, "mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY",
                "reviewDecision": "CHANGES_REQUESTED", "isDraft": False, "headRefOid": "abc", "baseRefName": "main"}

        def gh_run(cwd, *args, timeout=120):
            if args[:2] == ("pr", "view"):
                want = args[args.index("--json") + 1].split(",")
                return 0, json.dumps({k: v for k, v in view.items() if k in want}), ""
            return 0, json.dumps([{"name": "ci-gate", "bucket": "pass"}]), ""

        with mock.patch.object(tempo_ci, "gh_run", gh_run), mock.patch.object(tempo_fleet.tempo_os.shutil, "which", return_value="/bin/gh"):
            look = tempo_fleet.pr_look(u)
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.fleet_set("A", status="DONE", pr_status=[look])
        self.tick()
        out = self.step({})
        line = next((x for x in out if x.startswith("  PR: ")), "")
        self.assertTrue(line.startswith(f"  PR: {u}  state OPEN  ci green"), line)
        self.assertIn("conflicts", line)
        self.assertIn("review changes-requested", line)

    def test_a_pr_closed_without_a_merge_is_reported(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B", "after-merge")]))
        self.tick()
        u = "https://github.com/o/r/pull/5"
        self.fleet_set("A", status="DONE", pr_status=[{"url": u, "state": "OPEN", "ci": "green"}])
        self.tick()
        mem = {}
        self.assertIn(f"NEEDS YOU: camp-1 merge: A {u}", self.step(mem))
        self.fleet_set("A", pr_status=[{"url": u, "state": "CLOSED", "ci": "green"}])  # A stays DONE
        self.at(self.clock + 300)
        self.tick()
        self.assertEqual(self.step(mem), [f"NEEDS YOU: camp-1 closed-pr: A {u}"])
        self.assertEqual(self.step(mem), [])

    def test_holds_and_campaign_states(self):
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]))
        mem = {}
        self.step(mem)
        self.set_machine(free_pct=3)
        self.tick()
        self.assertEqual(self.step(mem), ["HOLD: camp-1 new starts held: memory: 3% free (min 10)"])
        self.set_machine(free_pct=4)
        self.tick()
        self.assertEqual(self.step(mem), [])  # the same hold, a new value: no new line
        self.set_machine(free_pct=50)
        self.tick()
        self.assertEqual(self.step(mem), ["HOLD: camp-1 released"])  # A is STARTING: no line yet
        self.run_main("pause", "camp-1")
        self.assertEqual(self.step(mem)[-1], "CAMPAIGN: camp-1 PAUSED 0/2 paused by you")
        self.run_main("resume", "camp-1")
        self.assertEqual(self.step(mem), ["CAMPAIGN: camp-1 RUNNING 0/2 resumed by you"])
        self.fleet_set("A", status="DONE")
        self.tick()
        self.tick()
        self.fleet_set("B", status="DONE")
        self.tick()
        lines = self.step(mem)
        self.assertEqual(lines[-1], f"CAMPAIGN: camp-1 DONE 2/2 summary: {self.rec()['summary']}")
        summary = Path(self.rec()["summary"]).read_text()
        self.assertIn("## Merge order", summary)

    def test_a_campaign_that_ended_before_the_watcher_is_not_reported(self):
        self.campaign(self.plan([node("A")]))
        r = self.rec()
        r.update(state="DONE", ended=self.clock - 100)
        tc._save(r)
        self.assertEqual(self.step({}, since=self.clock), [])

    def test_wait_exits_after_the_first_lines_and_watch_when_none_is_live(self):
        env = dict(self.env)
        out = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "status", "--watch"], capture_output=True,
                             text=True, env=env, timeout=60).stdout
        self.assertEqual(out.strip(), "CAMPAIGN: no campaign is live; the watcher ends")
        self.campaign(self.plan([node("A")]))
        r = self.rec()
        r["nodes"]["A"].update(status="STALLED", reason="quiet", started_at=self.clock)
        tc._save(r)
        out = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "status", "--wait"], capture_output=True,
                             text=True, env=env, timeout=60).stdout
        self.assertEqual(out.strip(), "NODE: camp-1/A STALLED A quiet")
        w = tc.watch_file()
        self.assertIsNone(w["pid"])
        out = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "status", "--watch", "--max", "0.3"],
                             capture_output=True, text=True, env=env, timeout=60).stdout
        self.assertNotIn("NODE:", out)  # nothing twice
        self.assertIn("the watcher ends after 0.3 s", out)


    def test_a_watcher_of_one_campaign_never_takes_another_sessions_watcher(self):
        # session 1 runs camp-1, session 2 camp-2, each with `status <ID> --watch`: neither takes the other's
        # watcher, and each prints only its own campaign's lines
        for cid in ("camp-1", "camp-2"):
            self.campaign(self.plan([node(f"A{cid[-1]}")], cid=cid))
            r = self.rec(cid)
            r["nodes"][f"A{cid[-1]}"].update(status="STALLED", reason="quiet", started_at=self.clock)
            tc._save(r)
        state_seed.seed_record("watcher", "campaign", {"pid": os.getpid(), "beat": self.clock, "since": 0, "seen": {}},
                               cache=self.tmp / "cache")
        self.assertEqual(tc.watch_step({}, 0, only="camp-2")[0], ["NODE: camp-2/A2 STALLED A2 quiet"])
        cmd = [PY, str(SCRIPTS / "tempo_campaign.py"), "status", "camp-1", "--wait"]
        out = subprocess.run(cmd, capture_output=True, text=True, env=self.env, timeout=60).stdout
        self.assertEqual(out.strip(), "NODE: camp-1/A1 STALLED A1 quiet")
        self.assertEqual(tc.watch_file()["pid"], os.getpid())  # the other watcher still runs
        mine = tc.watch_file("camp-1")
        self.assertEqual(list(mine["seen"]), ["camp-1"])
        r = self.rec()
        r.update(state="STOPPED", ended=self.clock)
        tc._save(r)
        out = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "status", "camp-1", "--watch"],
                             capture_output=True, text=True, env=self.env, timeout=60).stdout
        self.assertEqual(out.strip().splitlines()[-1], "CAMPAIGN: camp-1 is not live; the watcher ends")
        r = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), "status", "nope", "--watch"], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 3)


class Summary(Base):
    def test_merge_order_marks_stacked_chains(self):
        self.campaign(self.plan([node("A"), node("B"), node("C")], [edge("A", "B", "stack")]))
        r = self.rec()
        for k, n in (("A", 1), ("B", 2)):
            pr = {"url": f"https://github.com/o/r/pull/{n}", "state": "OPEN", "ci": "green"}
            r["nodes"][k].update(status="DONE", prs=[pr])
        r["nodes"]["C"].update(status="SKIPPED", reason="skipped by you")
        text = tc.write_summary(r).read_text()
        self.assertIn("- C SKIPPED Title C: skipped by you", text)
        self.assertIn("1. A https://github.com/o/r/pull/1\n", text)
        self.assertIn("2. B https://github.com/o/r/pull/2 (stacked on A: merge A first, then retarget this PR to "
                      "the base)", text)


class EndToEnd(Base):
    """start, the detached supervisor and repair, through the CLI, with the fake fleet."""

    def setUp(self):
        super().setUp()
        self.env["TEMPO_CAMPAIGN_HANDSHAKE"] = "30"

    def cli(self, *args, code=0):
        r = subprocess.run([PY, str(SCRIPTS / "tempo_campaign.py"), *map(str, args)], capture_output=True, text=True,
                           env=self.env, timeout=120)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def until(self, check, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if check():
                return
            time.sleep(0.1)
        log = tc.log_path("camp-1")
        self.fail(f"timed out; {self.fleet_state()}\n{log.read_text() if log.exists() else ''}")

    def test_start_runs_the_plan_to_the_end(self):
        f = self.write_plan(self.plan([node("A", lane="S"), node("B", lane="S")], [edge("A", "B")]))
        out = self.cli("start", f)
        self.assertIn("CHECK: OK 2 nodes", out)
        self.assertRegex(out, r"CAMPAIGN: camp-1 RUNNING 2 nodes, 2 waves, supervisor \d+")
        watch = shlex.join([sys.executable, str(SCRIPTS / "tempo_campaign.py"), "status", "camp-1", "--watch"])
        self.assertIn(f"WATCH: {watch}", out)
        self.cli("start", f, code=1)  # already live
        self.until(lambda: "A" in self.fleet_state()["records"])
        self.fleet_set("A", status="DONE")
        self.until(lambda: "B" in self.fleet_state()["records"])
        self.fleet_set("B", status="DONE")
        self.until(lambda: (tc.load("camp-1") or {}).get("state") == "DONE")
        rec = tc.load("camp-1")
        self.assertTrue(Path(rec["summary"]).exists())
        self.until(lambda: tc.load("camp-1").get("supervisor_pid") is None)
        self.assertIn("CAMPAIGN: camp-1  DONE  2/2 done", self.cli("status"))

    def test_start_refuses_open_questions_and_live_keys(self):
        f = self.write_plan(self.plan([node("A", questions=[{"q": "which?", "recommendation": "x"}])]))
        self.assertIn("open questions on A", self.cli("start", f, code=1))
        f = self.write_plan(self.plan([node("A")]))
        self.fleet_set("A", status="RUNNING", created=time.time())
        self.assertIn("A live in the fleet", self.cli("start", f, code=1))
        self.assertIsNone(tc.load("camp-1"))

    def test_repair_takes_over_an_orphaned_campaign(self):
        self.campaign(self.plan([node("A")]))
        dead = subprocess.Popen([PY, "-c", "pass"])
        dead.wait()
        r = self.rec()
        r["supervisor_pid"] = dead.pid
        tc._save(r)
        self.assertIn("CAMPAIGN: camp-1  ORPHANED", self.cli("status"))
        out = self.cli("repair")
        self.assertRegex(out, r"CAMPAIGN: camp-1 RUNNING supervisor \d+")
        self.assertEqual(tc.shown_state(tc.load("camp-1")), "RUNNING")
        self.until(lambda: "A" in self.fleet_state()["records"])  # the new supervisor carries on
        self.assertEqual(self.cli("repair").strip(), "REPAIR: nothing orphaned")


class FakeFleet(Base):
    def test_its_writes_are_whole_and_none_is_lost(self):
        # the EndToEnd tests read the fake's file while a real supervisor runs it
        self.fleet_set("A", status="RUNNING")
        procs = [subprocess.Popen([PY, str(self.fake_py), "resume", "A"], env=self.env, stdout=subprocess.DEVNULL)
                 for _ in range(12)]
        while any(p.poll() is None for p in procs):
            self.fleet_state()  # never a half-written file
        for p in procs:
            self.assertEqual(p.wait(), 0)
        self.assertEqual(self.fleet_state()["records"]["A"]["writes"], 12)


class WorkspaceNodePrs(Base):
    """GitHub issue #237: a workspace node recorded two PRs. The first merged; the second is OPEN, green and approved,
    and only waits on a merge that never came (auto-merge did not fire). Its worker watches the children's PRs in its
    session (fleet RUNNING), its task at CI-WAIT with a 6.8.1 next line that says so."""
    A1 = "https://github.com/o/r1/pull/5"
    B2 = "https://github.com/o/r2/pull/8"
    NEXT = "CI-WAIT 6.8.1: o/r2#8 green and approved, waiting on merge; o/r1#5 merged"

    def two_prs(self):
        return [{"url": self.A1, "state": "MERGED", "ci": "green"}, {"url": self.B2, "state": "OPEN", "ci": "green"}]

    def stuck_on_merge(self):
        """A (workspace) > B after-pr. A's first PR was read at its watch, then it merged and the second PR, marked
        ready, went green and approved: the worker says it waits on a merge."""
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), delivery="per-node")
        self.tick()
        self.fleet_set("A", status="CI-WAIT", pr_status=[{"url": self.A1, "state": "OPEN", "ci": "pending"}],
                       task_state={"status": "RUNNING", "stage": "CI-WAIT",
                                   "next": "CI-WAIT: children watch their PRs (6.8.1)"})
        self.tick()
        self.fleet_set("A", status="RUNNING", pr_status=self.two_prs(),
                       task_state={"status": "RUNNING", "stage": "CI-WAIT", "next": self.NEXT})
        for _ in range(3):
            self.at(self.clock + 121)
            self.tick()

    def test_the_node_row_shows_the_open_pr_not_the_merged_first_one(self):
        x = {"id": "A", "status": "CI-WAIT", "weight": 2, "wave": 0, "key": "A", "reason": "", "usd": None,
             "prs": self.two_prs()}
        self.assertEqual(tc.node_line(x), f"  A  CI-WAIT  w2  wave 0  A  $-  {self.B2}  ci green")

    def test_a_second_pr_that_only_waits_on_a_merge_raises_the_merge_need(self):
        self.stuck_on_merge()
        need = tc.status_body()["campaigns"][0]["needs_you"]
        self.assertIn(("merge", "A", self.B2), [(x["kind"], x["node"], x["pr"]) for x in need])
        self.assertIn(f"NEEDS YOU: camp-1 merge: A {self.B2}", tc.watch_step({}, 0)[0])

    def test_an_open_green_second_pr_meets_an_after_pr_edge(self):
        self.stuck_on_merge()
        self.assertIn("B", self.started(), self.rec()["nodes"]["B"]["reason"])


class Stacked(Base):
    """#240: one stacked PR by default."""

    def origin(self, branches):
        """self.repo with an origin holding main and one branch per {name: {file: text}}, each off main."""
        def g(*a):
            return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                  check=True, capture_output=True, text=True).stdout
        bare = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        g("config", "user.name", "t")
        g("config", "user.email", "t@t")
        g("checkout", "-q", "-b", "main")
        (self.repo / "CHANGELOG.md").write_text("## Unreleased\n\n- old\n")
        (self.repo / "code.py").write_text("x = 0\n")
        g("add", "CHANGELOG.md", "code.py")
        g("commit", "-q", "-m", "base")
        g("remote", "add", "origin", str(bare))
        g("push", "-q", "origin", "main")
        for name, files in branches.items():
            g("checkout", "-q", "-b", name, "main")
            for f, text in files.items():
                (self.repo / f).write_text(text)
            g("commit", "-q", "-am", name)
            g("push", "-q", "origin", name)
        g("checkout", "-q", "main")
        return g

    def park(self, key, n, merge=None):
        """The worker of `key` parked on its own green PR's merge, its task state on branch feat/<key>."""
        url = f"https://github.com/o/r/pull/{n}"
        d = self.repo / ".tempo" / key
        d.mkdir(parents=True, exist_ok=True)
        self.fleet_set(key, task_dir=str(d))
        state_seed.seed_task(d.parent, d.name, {"task_branch": f"feat/{key}", "base_branch": "main", "pr": url,
                                                  "prs": []})
        self.wait_as(key, "merge")
        pr = {"url": url, "state": "OPEN", "ci": "green", **({"merge": merge} if merge else {})}
        self.fleet_set(key, pr_status=[pr])

    def two_parked(self, a, b, **settings):
        self.origin({"feat/A": a, "feat/B": b})
        self.campaign(self.plan([node("A", ticket="gh-1"), node("B", ticket="gh-2")]), **settings)
        self.tick()
        self.park("A", 1)
        self.park("B", 2)
        self.tick()
        self.at(self.clock + 121)
        self.tick()

    LOG_A = {"CHANGELOG.md": "## Unreleased\n\n- A\n- old\n"}
    LOG_B = {"CHANGELOG.md": "## Unreleased\n\n- B\n- old\n"}

    def test_parked_green_nodes_finish_the_campaign_and_ask_for_no_merge(self):
        self.two_parked(self.LOG_A, self.LOG_B)
        self.assertEqual(self.rec()["state"], "DONE")
        self.assertEqual(tc.status_body()["campaigns"][0]["needs_you"], [])

    def test_per_node_delivery_still_asks(self):
        self.two_parked(self.LOG_A, self.LOG_B, delivery="per-node")
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.assertEqual([x["kind"] for x in tc.status_body()["campaigns"][0]["needs_you"]], ["merge", "merge"])

    def test_stack_keeps_both_changelog_lines_and_writes_the_body(self):
        self.two_parked(self.LOG_A, self.LOG_B)
        out = self.run_main("stack", "camp-1")
        self.assertIn("STACKED: 2 nodes feat/campaign-camp-1 base main", out)
        wt = tc.rec_dir("camp-1") / "stack" / "repo"
        self.assertEqual((wt / "CHANGELOG.md").read_text(), "## Unreleased\n\n- A\n- B\n- old\n")
        body = wt.with_name("repo.pr.md").read_text()
        self.assertIn("Closes #1", body)
        self.assertIn("Closes #2", body)
        self.assertIn("STACKED:", self.run_main("stack", "camp-1"))  # again: nothing left to merge

    def test_stack_stops_on_a_real_conflict_and_goes_on_once_committed(self):
        self.two_parked({"code.py": "x = 1\n"}, {"code.py": "x = 2\n"})
        out = self.run_main("stack", "camp-1", code=1)
        self.assertIn("CONFLICT: B code.py", out)
        wt = tc.rec_dir("camp-1") / "stack" / "repo"
        self.assertIn("uncommitted", self.run_main("stack", "camp-1", code=1))
        (wt / "code.py").write_text("x = 3\n")
        subprocess.run(["git", "-C", str(wt), "commit", "-q", "-am", "resolve"], check=True)
        self.assertIn("STACKED: 2 nodes", self.run_main("stack", "camp-1"))

    def test_release_stops_the_parked_workers(self):
        self.two_parked(self.LOG_A, self.LOG_B)
        self.assertIn("not stacked yet", self.run_main("release", "camp-1", "--pr", "https://github.com/o/r/pull/9", code=1))
        self.assertEqual(self.calls("stop"), [])
        self.run_main("stack", "camp-1")
        with mock.patch.object(tc, "end_task", lambda d, pr: None):
            out = self.run_main("release", "camp-1", "--pr", "https://github.com/o/r/pull/9")
        self.assertIn("CLOSE: https://github.com/o/r/pull/1", out)
        self.assertEqual([c[1] for c in self.calls("stop")], ["A", "B"])
        self.assertEqual(self.st("A"), "DONE")
        self.assertIn("CLOSE: https://github.com/o/r/pull/2", self.run_main("release", "camp-1", "--pr", "https://github.com/o/r/pull/9"))

    def test_a_release_that_failed_partway_completes_and_a_done_node_records_the_stacked_pr(self):
        self.two_parked(self.LOG_A, self.LOG_B)
        self.run_main("stack", "camp-1")
        tc.update("camp-1", lambda r: r["nodes"]["B"].update(status="DONE", wait_kind=None))
        ended = []

        def end(d, pr):  # as the real one: the task now names the stacked PR, not the node's
            ended.append((Path(d).name, pr))
            state_seed.seed_task(Path(d).parent, Path(d).name, {**tempo_state.read(d), "pr": pr or "x"})
        args = ("release", "camp-1", "--pr", "https://github.com/o/r/pull/9")
        with mock.patch.object(tc, "end_task", end):
            with mock.patch.object(tc, "stop_own", lambda *a, **k: (None, "fleet could not be read")):
                self.assertIn("A: its PR stays open", self.run_main(*args, code=1))
            out = self.run_main(*args)
        self.assertIn("CLOSE: https://github.com/o/r/pull/1", out)
        self.assertIn("CLOSE: https://github.com/o/r/pull/2", out)
        self.assertIn(("B", "https://github.com/o/r/pull/9"), ended)

    def test_release_keeps_a_pr_that_gained_commits_after_the_stack(self):
        self.two_parked(self.LOG_A, self.LOG_B)
        self.run_main("stack", "camp-1")
        for args in (["checkout", "-q", "feat/B"], ["commit", "-q", "--allow-empty", "-m", "late"],
                     ["push", "-q", "origin", "feat/B"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)
        with mock.patch.object(tc, "end_task", lambda d, pr: None):
            out = self.run_main("release", "camp-1", "--pr", "https://github.com/o/r/pull/9", code=1)
        self.assertIn("B: its PR stays open: feat/B has commits", out)
        self.assertNotIn("CLOSE: https://github.com/o/r/pull/2", out)
        self.assertEqual([c[1] for c in self.calls("stop")], ["A"])

    def test_a_node_stacked_on_another_one_is_part_of_the_same_stack(self):
        self.two_parked(self.LOG_A, self.LOG_B)
        d = self.repo / ".tempo" / "B"
        state_seed.seed_task(d.parent, "B", {**tempo_state.read(d), "base_branch": "feat/A"})
        self.assertIn("STACKED: 2 nodes feat/campaign-camp-1 base main", self.run_main("stack", "camp-1"))

    def test_a_node_built_on_one_that_is_not_delivered_is_left_out(self):
        self.two_parked(self.LOG_A, self.LOG_B)
        d = self.repo / ".tempo" / "B"
        state_seed.seed_task(d.parent, "B", {**tempo_state.read(d), "base_branch": "feat/A"})
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="SKIPPED"))
        out = self.run_main("stack", "camp-1")
        self.assertIn("B: https://github.com/o/r/pull/2 is left out: it is built on A", out)
        self.assertNotIn("STACKED:", out)

    def test_the_conflict_need_names_the_files_and_rebuild_redoes_the_node(self):
        g = self.origin({"feat/A": {"code.py": "x = 1\n"}})
        (self.repo / "code.py").write_text("x = 9\n")
        g("commit", "-q", "-am", "base moves")
        g("push", "-q", "origin", "main")
        self.campaign(self.plan([node("A")]), delivery="per-node")
        self.tick()
        self.park("A", 1, merge="conflicts")
        self.tick()
        self.at(self.clock + 121)
        self.tick()
        (need,) = tc.status_body()["campaigns"][0]["needs_you"]
        self.assertIn("in code.py: a rebase may not be enough", need["text"])
        self.assertIn("--rebuild takes a DONE node", self.run_main("retry", "camp-1", "A", "--rebuild", code=1))
        self.fleet_set("A", status="DONE")
        self.tick()
        self.at(self.clock + 121)
        self.tick()
        self.run_main("retry", "camp-1", "A", "--rebuild")
        self.tick()
        self.assertEqual(len(self.calls("start")), 2)
        self.assertIn("conflicts with its base", self.calls("start")[-1][-1])

    def test_a_session_pick_is_marked_and_listed(self):
        self.campaign(self.plan([node("A")]))
        self.tick()
        self.ask("A")
        self.tick()
        self.run_main("answer", "camp-1", "A", "--by", "session", "--", "(a) keep it")
        self.assertEqual(self.calls("answer")[0][-1], tc.SESSION_PICK + "(a) keep it")
        self.assertIn("- A: (a) keep it", tc.write_summary(self.rec()).read_text())


class Guard(Base):
    def test_the_spawn_guard_lets_the_campaign_watcher_run_in_the_background(self):
        task = self.tmp / "other" / ".tempo" / "T-001"
        task.mkdir(parents=True)
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        env = {**self.env, "TEMPO_OWNER": "4242"}
        register(self.tmp / "cache", [task], env)

        def hook(cmd):
            return subprocess.run([PY, str(PLUGIN / "hooks" / "guard_spawn.py")], capture_output=True, text=True,
                                  input=json.dumps({"tool_input": {"command": cmd, "run_in_background": True}}),
                                  env=env).stdout
        self.assertEqual(hook(f"python3 {SCRIPTS}/tempo_campaign.py status --wait"), "")
        self.assertEqual(hook(f"python3 '{SCRIPTS}/tempo_campaign.py' status --watch"), "")
        self.assertIn("deny", hook(f"python3 {SCRIPTS}/tempo_campaign.py status --wait; sleep 999"))
        self.assertIn("deny", hook(f"python3 {SCRIPTS}/tempo_campaign.py _supervise camp-1"))


class ResumeStopped(Base):
    """#300: `resume ID` revives a STOPPED campaign; the nodes `stop` ended go on."""

    def running(self, nodes=("A",), edges=(), **settings):
        self.campaign(self.plan([node(x, lane="S") for x in nodes], edges), **settings)
        self.tick()
        self.tick()

    def stop_and_resume(self, *between):
        self.run_main("stop", "camp-1")
        for f in between:
            f()
        self.run_main("resume", "camp-1")
        self.tick()
        self.tick()

    def test_nodes_that_ended_without_the_stop_stay_ended(self):
        self.cap = 5
        self.running("ABCD", retries=0)
        self.fleet_set("D", status="FAILED", reason="boom")
        self.tick()
        self.fleet_set("A", status="ABORTED")  # before the stop, which the campaign has not read yet
        self.run_main("skip", "camp-1", "B", "--stop")
        self.stop_and_resume()
        self.assertEqual([self.st(x) for x in "ABCD"], ["ABORTED", "SKIPPED", "RUNNING", "FAILED"])
        self.assertEqual([c[1] for c in self.calls("resume")], ["C"])
        self.assertEqual(sorted(self.started()), ["A", "B", "C", "D"])

    def test_the_stopped_worker_is_told_the_campaign_was_stopped(self):
        self.running()
        self.stop_and_resume()
        words = self.calls("resume")[0][-1]
        self.assertTrue(words.startswith(tc.RETRY_NOTE), words)
        self.assertIn("stopped", words)
        self.assertNotIn("failed", words)

    def test_a_node_stopped_before_the_campaign_read_its_worker_keeps_that_worker(self):
        self.campaign(self.plan([node("A")]))
        self.tick()  # started, its fleet record not read yet
        self.stop_and_resume()
        self.assertEqual(([c[1] for c in self.calls("resume")], self.started(), self.st("A")),
                         (["A"], ["A"], "RUNNING"))

    def test_a_campaign_stopped_with_no_mark_on_its_nodes_revives_too(self):
        self.running()

        def unmark():
            tc.update("camp-1", lambda r: r["nodes"]["A"].pop("stop_ended", None) and None)
        self.stop_and_resume(unmark)
        self.assertEqual(([c[1] for c in self.calls("resume")], self.st("A")), (["A"], "RUNNING"))

    def test_resume_twice_sends_the_worker_one_resume(self):
        self.running()
        self.stop_and_resume()
        self.assertIn("nothing to resume", self.run_main("resume", "camp-1", code=1))
        self.tick()
        self.assertEqual(len(self.calls("resume")), 1)

    def test_kept_workers_are_followed_again_with_no_second_start_or_resume(self):
        self.running()
        self.run_main("stop", "camp-1", "--keep-workers")
        self.run_main("resume", "camp-1")
        self.tick()
        self.fleet_set("A", status="DONE")
        self.tick()
        self.assertEqual((self.st("A"), self.started(), self.calls("resume")), ("DONE", ["A"], []))

    def test_a_node_whose_record_is_gone_starts_fresh(self):
        self.running()
        self.stop_and_resume(lambda: self.fleet_drop("A"))
        self.assertEqual((self.started(), self.calls("resume"), self.st("A")), (["A", "A"], [], "RUNNING"))

    def test_a_node_whose_pr_closed_during_the_stop_starts_fresh(self):
        self.running()
        url = "https://github.com/o/r/pull/7"
        self.stop_and_resume(lambda: self.fleet_set("A", pr_status=[{"url": url, "state": "CLOSED"}]))
        self.assertEqual((self.started(), self.calls("resume")), (["A", "A"], []))
        self.assertIn(url, self.calls("start")[-1][-1])

    def test_a_node_whose_closed_pr_the_campaign_had_read_starts_fresh(self):
        self.running()
        url = "https://github.com/o/r/pull/7"
        tc.update("camp-1", lambda r: r["nodes"]["A"].update(prs=[{"url": url, "state": "CLOSED", "ci": "-"}]))
        self.stop_and_resume()
        self.assertEqual((self.started(), self.calls("resume")), (["A", "A"], []))

    def test_resume_waits_for_a_stop_that_is_still_stopping_workers(self):
        self.running("AB")

        def spawn(cid):  # as the real one: the new supervisor's pid is in the record
            tc.update(cid, lambda r: r.update(supervisor_pid=4242))
            return 4242
        got, waited = [], []
        thread = threading.Thread(target=lambda: got.append(tc.main(["resume", "camp-1"])), daemon=True)

        def resume():
            thread.start()
            thread.join(1)
            waited.append(thread.is_alive())
        with mock.patch.object(tc, "spawn_supervisor", spawn):
            with self.inside(("stop", "A"), resume):
                self.run_main("stop", "camp-1")
            thread.join(10)
        self.assertEqual((waited, got), ([True], [0]))
        r = self.rec()
        self.assertEqual((r["state"], r["supervisor_pid"]), ("RUNNING", 4242))
        self.assertEqual([r["nodes"][x]["retry_queued"] for x in "AB"], ["resume", "resume"])
        self.tick()
        self.tick()
        self.assertEqual(sorted(c[1] for c in self.calls("resume")), ["A", "B"])

    def test_stop_and_resume_of_a_missing_campaign_make_no_folder(self):
        for verb in ("stop", "resume"):
            self.run_main(verb, "camp-9", code=3)
        self.assertFalse(tc.rec_dir("camp-9").exists())

    @contextlib.contextmanager
    def failing_stop(self, key):
        real = tc.fleet

        def fleet(*args, **kw):
            if args[:2] == ("stop", key):
                return subprocess.CompletedProcess(args, 127, "", "timed out after 120 seconds")
            return real(*args, **kw)
        with mock.patch.object(tc, "fleet", fleet):
            yield

    def stop_failing_at_a(self):
        self.running("AB")
        with self.failing_stop("A"):
            self.run_main("stop", "camp-1", code=1)

    def resume_and_tick(self):
        self.run_main("resume", "camp-1")
        self.tick()
        self.tick()

    def resumed(self):
        return sorted(c[1] for c in self.calls("resume"))

    def test_a_node_whose_stop_failed_and_whose_worker_then_ended_is_resumed(self):
        self.stop_failing_at_a()
        self.fleet_set("A", status="ABORTED", reason="stopped by you")
        self.resume_and_tick()
        self.assertEqual((self.resumed(), self.st("A")), (["A", "B"], "RUNNING"))

    def test_a_second_stop_keeps_the_node_whose_first_stop_failed(self):
        self.stop_failing_at_a()
        self.fleet_set("A", status="ABORTED", reason="stopped by you")
        self.run_main("stop", "camp-1")
        self.resume_and_tick()
        self.assertEqual((self.resumed(), self.st("A")), (["A", "B"], "RUNNING"))

    def test_a_node_whose_stop_failed_and_still_runs_is_followed(self):
        self.stop_failing_at_a()
        self.assertTrue(self.rec()["nodes"]["A"].get("stop_ended"))
        self.resume_and_tick()
        self.assertEqual((self.resumed(), self.st("A")), (["B"], "RUNNING"))
        self.assertNotIn("stop_ended", self.rec()["nodes"]["A"])

    def test_a_node_whose_stop_failed_and_then_finished_stays_done(self):
        self.stop_failing_at_a()
        self.fleet_set("A", status="DONE")
        self.resume_and_tick()
        self.assertEqual((self.resumed(), self.st("A")), (["B"], "DONE"))

    def test_resume_is_refused_while_a_marked_node_cannot_be_read(self):
        self.stop_failing_at_a()
        with mock.patch.object(tc, "own_fleet", lambda n, key: ("unknown", None)):
            self.refused_unchanged("fleet could not be read for A")

    def stop_dies_in(self, key):
        class Died(Exception):
            pass

        def die():
            raise Died()
        with self.assertRaises(Died):
            with self.inside(("stop", key), die, after=True):
                self.run_main("stop", "camp-1")

    def test_a_stop_that_dies_half_way_leaves_every_node_resumable(self):
        self.running("AB")
        self.stop_dies_in("A")
        self.resume_and_tick()
        self.assertEqual((self.resumed(), [self.st(x) for x in "AB"]), (["A"], ["RUNNING", "RUNNING"]))

    def test_a_stop_that_dies_does_not_revive_a_node_ended_before_it(self):
        self.running("AB")
        self.fleet_set("A", status="ABORTED")
        self.stop_dies_in("B")
        self.resume_and_tick()
        self.assertEqual((self.resumed(), self.st("A")), (["B"], "ABORTED"))

    # ---- the table of what a stop ended (live nodes, claims, ended nodes with a sent command)

    def anew(self):
        self.save_fleet({"records": {}})
        self.state_file.with_name(self.state_file.name + ".calls").unlink(missing_ok=True)
        self.running("AB", retries=0)  # no automatic retry: only the revive sends a resume

    def claim_a(self, key="A", record="ABORTED", age=300, moved=0):
        """The node is STARTING on a fleet resume over its ended record, `age` seconds old; `moved`: status changes
        of the record since the claim."""
        self.fleet_set(key, status=record, reason="boom")
        moves = self.fleet_state()["records"][key]["moves"]
        tc.update("camp-1", lambda r: r["nodes"][key].update(
            status="STARTING", retry_moves=moves - moved, fleet_moves=moves - moved, retry_at=self.clock - age))

    def test_a_resume_that_never_reached_the_fleet_is_resumed_after_a_stop(self):
        for case, key, record, dies in (("retry", "A", "ABORTED", False), ("automatic retry", "A", "FAILED", False),
                                        ("the stop dies first", "B", "ABORTED", True)):
            with self.subTest(case):
                self.anew()
                self.claim_a(key, record)
                if dies:
                    self.stop_dies_in("A")
                else:
                    self.run_main("stop", "camp-1")
                self.assertNotIn(["stop", key], self.calls("stop"))  # there is no worker to stop
                self.resume_and_tick()
                self.assertEqual((self.resumed().count(key), self.st(key)), (1, "RUNNING"))

    def test_a_resume_still_on_its_way_at_the_stop_is_sent_once_when_it_never_lands(self):
        self.anew()
        self.claim_a(age=0)
        self.run_main("stop", "camp-1", code=1)
        self.resume_and_tick()
        self.assertEqual(self.resumed(), ["B"])
        self.at(self.clock + tc.START_LOST_S + 1)
        self.tick()
        self.tick()
        self.assertEqual((self.resumed(), self.st("A")), (["A", "B"], "RUNNING"))

    def test_a_resume_that_landed_and_whose_worker_then_ended_stays_ended(self):
        for record in ("ABORTED", "FAILED"):
            with self.subTest(record):
                self.anew()
                self.claim_a(record=record, moved=2)
                self.run_main("stop", "camp-1")
                self.resume_and_tick()
                self.assertEqual((self.resumed(), self.st("A")), (["B"], record))

    def test_an_ended_node_with_a_sent_command_keeps_its_status_through_a_stop(self):
        for status, record in (("DONE", "DONE"), ("DONE", None), ("ABORTED", "ABORTED"), ("ABORTED", None)):
            with self.subTest(f"{status}, record {record or 'gone'}"):
                self.anew()
                if record:
                    self.fleet_set("A", status=record)
                    moves = self.fleet_state()["records"]["A"]["moves"]
                else:
                    moves = self.rec()["nodes"]["A"]["fleet_moves"]
                    self.fleet_drop("A")
                q = {"verb": "resume", "words": "", "moves": moves, "sent_at": self.clock - 300, "why": None,
                     "open": False}
                tc.update("camp-1", lambda r: r["nodes"]["A"].update(status=status, reason="as it ended",
                                                                     fleet_moves=moves, queued_resume=q))
                self.run_main("stop", "camp-1")
                a = self.rec()["nodes"]["A"]
                self.assertEqual((a["status"], a["reason"], a["queued_resume"], a.get("stop_ended")),
                                 (status, "as it ended", None, None))
                self.resume_and_tick()
                self.assertEqual((self.resumed(), self.st("A")), (["B"], status))

    def test_the_other_rows_of_what_a_stop_ends(self):
        def sent(status):
            def f():
                moves = self.fleet_state()["records"]["A"]["moves"]
                q = {"verb": "resume", "words": "", "moves": moves, "sent_at": self.clock - 300, "why": None,
                     "open": False}
                tc.update("camp-1", lambda r: r["nodes"]["A"].update(status=status, fleet_moves=moves,
                                                                     queued_resume=q))
            return f

        def lapsed():  # a claim over a worker that runs again
            moves = self.fleet_state()["records"]["A"]["moves"]
            tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="STARTING", retry_moves=moves - 1,
                                                                 retry_at=self.clock - 300))

        def lapsed_gone():
            lapsed()
            self.fleet_drop("A")

        def start_claim(record):
            def f():
                tc.update("camp-1", lambda r: r["nodes"]["A"].update(status="STARTING", started_at=self.clock,
                                                                     fleet_created=None))
                if record:
                    self.fleet_set("A", status=record, created=self.clock)
                else:
                    self.fleet_drop("A")
            return f
        # case: (at the stop, fleet resumes of A, fleet starts of A, A's status after)
        rows = {"ended, its sent command runs": (sent("DONE"), 1, 1, "RUNNING"),
                "live, record gone": (lambda: self.fleet_drop("A"), 0, 2, "RUNNING"),
                "start claim, running": (start_claim("RUNNING"), 1, 1, "RUNNING"),
                "start claim, ended": (start_claim("DONE"), 0, 1, "DONE"),
                "start claim, record gone": (start_claim(None), 0, 2, "RUNNING"),
                "lapsed claim, running": (lapsed, 1, 1, "RUNNING"),
                "lapsed claim, record gone": (lapsed_gone, 0, 2, "RUNNING")}
        for case, (at_stop, resumes, starts, status) in rows.items():
            with self.subTest(case):
                self.anew()
                at_stop()
                self.run_main("stop", "camp-1")
                self.resume_and_tick()
                self.assertEqual((self.resumed().count("A"), self.started().count("A"), self.st("A")),
                                 (resumes, starts, status))
                self.assertNotIn("stop_ended", self.rec()["nodes"]["A"])

    def test_an_unreadable_fleet_list_does_not_revive_a_node_ended_before_the_stop(self):
        self.anew()
        self.fleet_set("A", status="ABORTED")
        with mock.patch.object(tc, "fleet_records", lambda: None):
            self.run_main("stop", "camp-1")
        self.resume_and_tick()
        self.assertEqual((self.resumed(), self.st("A")), (["B"], "ABORTED"))

    def refused_unchanged(self, want, *args):
        before = self.rec()
        out = self.run_main("resume", "camp-1", *args, code=1)
        self.assertIn(want, out)
        self.assertEqual(self.rec(), before)

    def test_resume_over_a_cap_is_refused_and_changes_nothing(self):
        self.running(max_hours=5)
        self.fleet_set("A", runs=[{"usd": 4}])
        self.tick()
        self.run_main("stop", "camp-1")
        self.refused_unchanged("max_usd 3 reached", "--max-usd", "3")
        self.at(self.clock + 6 * 3600)
        self.refused_unchanged("max_hours 5 reached")
        self.run_main("resume", "camp-1", "--max-hours", "10")
        self.assertEqual(self.rec()["state"], "RUNNING")

    def test_resume_is_refused_while_another_live_campaign_has_a_key(self):
        self.running()
        self.fleet_set("A", status="DONE")  # a finished node's key counts too
        self.tick()
        tc.update("camp-1", lambda r: r.update(state="STOPPED"))
        self.campaign(self.plan([node("A")], cid="camp-2"))
        self.refused_unchanged("A (camp-2)")

    def test_a_node_command_on_a_stopped_campaign_points_to_resume(self):
        self.running("ABC", [edge("B", "C")])
        self.fleet_set("B", status="DONE")
        self.tick()
        tc.update("camp-1", lambda r: r["nodes"]["C"].update(status="PENDING"))
        self.run_main("stop", "camp-1")
        before = self.rec()
        for nid in "ABC":  # ended by the stop, done, not started
            for verb in ("retry", "resume"):
                with self.subTest(f"{verb} {nid}"):
                    out = self.run_main(verb, "camp-1", nid, code=1)
                    self.assertIn("camp-1 is STOPPED; resume camp-1 continues it", out)
        self.assertEqual(self.rec(), before)


class NotUtf8(Base):
    def test_a_byte_that_is_not_utf8_in_its_command_does_not_hide_it(self):
        p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", "_supervise", "C-1", "caf\udce9"],
                             stdin=subprocess.PIPE)
        self.addCleanup(p.communicate)
        self.assertTrue(tc.sup_alive({"supervisor_pid": p.pid, "id": "C-1"}))


class NoImport(unittest.TestCase):
    """A campaign's own calls start no import: its command already did, and an import deletes old files."""

    def test_its_state_commands(self):
        for code in (0, 1):  # 1: the DONE is refused, so the wait is set again
            with self.subTest(code=code), mock.patch.object(tc, "read_state", return_value={"waiting": "w.md"}), \
                    mock.patch.object(tc.subprocess, "run",
                                      side_effect=lambda cmd, **kw: subprocess.CompletedProcess(
                                          cmd, code if "set" in cmd else 0, "", "")) as run:
                tc.end_task("/nowhere/.tempo/T-001")
                calls = [c.args[0][2:4] for c in run.call_args_list]
                self.assertEqual(calls, [["--no-import", "wait"], ["--no-import", "set"]]
                                 + ([["--no-import", "wait"]] if code else []))

    def test_its_fleet_commands(self):
        with mock.patch.object(tc.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            tc.fleet("status", "--json")
        self.assertEqual(run.call_args.kwargs["env"]["TEMPO_NO_IMPORT"], "1")


if __name__ == "__main__":
    unittest.main()
