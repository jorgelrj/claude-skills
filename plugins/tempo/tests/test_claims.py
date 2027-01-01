"""Claiming a batch's tickets at the start, and handing them back (#282): tempo_config.py claim and unclaim against a
fake atl.py and a fake gh, and the campaign and fleet commands that run them. No tracker is ever reached."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_campaign as tcamp
import test_config as tconf
import test_fleet as tfleet
import state_seed
import tempo_db
import tempo_state

# The cards live in a JSON file: key -> {status, cat, who, subs}. `moves` maps a status to its category.
ATL = r'''
import atexit, json, os, sys, time
f = @DB@
while True:  # one at a time: claim runs several cards at once
    try:
        os.mkdir(f + ".lock"); break
    except FileExistsError:
        time.sleep(0.01)
atexit.register(os.rmdir, f + ".lock")
db = json.load(open(f))
cmd, key = sys.argv[2], sys.argv[3]
def save():
    json.dump(db, open(f, "w"))
if cmd == "search":
    if "-p" not in sys.argv or sys.argv[sys.argv.index("-p") + 1] != key.split()[2].split("-")[0]:
        sys.exit("atl: name a project (-p KEY)")  # as the real one
    k = key.split()[2]
    print(json.dumps([{"key": k}] if db[k]["who"] == "me" else [])); sys.exit(0)
c = db.get(key)
if c is None or c.get("down"):
    sys.exit("atl: %s boom" % key)
if cmd == "get":
    print(json.dumps({"key": key, "fields": {
        "status": {"name": c["status"], "statusCategory": {"key": c["cat"]}},
        "assignee": {"displayName": c["who"]} if c["who"] else None,
        "subtasks": [{"key": s} for s in c.get("subs", [])]}}))
elif cmd == "assign":
    c["who"] = None if sys.argv[4] == "none" else sys.argv[4]; save()
elif cmd == "move":
    to = {"Start work": "In Progress"}.get(sys.argv[4], sys.argv[4])  # a transition's name
    c["status"] = to; c["cat"] = {"To Do": "new", "Backlog": "new"}.get(to, "indeterminate"); save()
else:
    sys.exit("atl: unexpected %s" % sys.argv[1:])
'''
CONFIG = """version: 1
task:
  trackers:
    - type: jira
      ticket_pattern: "\\\\b(POD-\\\\d+)\\\\b"
      sync: {assign: true, start: In Progress}
"""


def card(status="To Do", cat="new", who=None, subs=()):
    return {"status": status, "cat": cat, "who": who, "subs": list(subs)}


def fake_atl(home, db):
    d = Path(home) / "plugins" / "cache" / "m" / "atlassian-multi" / "0.2.0" / "skills" / "atlassian-multi" / "scripts"
    d.mkdir(parents=True, exist_ok=True)
    (d / "atl.py").write_text(ATL.replace("@DB@", repr(str(db))))


@unittest.skipIf(tconf.SKIP, tconf.SKIP)
class ConfigClaims(unittest.TestCase):
    write = tconf.Config.write

    def cfg(self, *args, code=0):
        r = subprocess.run([*tconf.RUN, str(tconf.CONFIG / "scripts" / "tempo_config.py"),
                            "--repo", str(self.repo), *map(str, args)],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def setUp(self):
        tconf.Config.setUp(self)
        self.db, self.rec = self.tmp / "db.json", "fleet:c.0"  # the record's name in the store
        fake_atl(self.tmp / "claude", self.db)
        self.write(CONFIG)

    def cards(self, **new):
        if new:
            self.db.write_text(json.dumps({k.replace("_", "-"): v for k, v in new.items()}))
        return json.loads(self.db.read_text())

    def claim(self, *items):
        return self.cfg("claim", "--record", str(self.rec), *[f"--item={i}" for i in items]).splitlines()

    def unclaim(self, *labels):
        return self.cfg("unclaim", "--record", str(self.rec), *[f"--item={i}" for i in labels]).splitlines()

    def held(self):
        """{card: entry} of the record, as the store has it."""
        with mock.patch.dict(os.environ, self.env):
            return {k.split("/")[1]: e for k, e in tempo_state.records("claims", f"{self.rec}/").items()}

    def test_a_dead_holder_keeps_no_claim_record(self):
        self.cards(POD_1=card())
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        with mock.patch.dict(os.environ, self.env), tempo_state.lease("claims:fleet:c.0"):
            with tempo_db.open_backend(tempo_db.location()).write() as db:
                db.run("UPDATE leases SET pid = ?", (ended.pid,))
            self.assertEqual(self.claim("a=POD-1"), ["CLAIMED: POD-1 To Do -> In Progress, assigned to you"])

    def test_the_ticket_and_its_open_subtasks_are_claimed_and_handed_back(self):
        self.cards(POD_1=card(subs=["POD-2", "POD-3"]), POD_2=card("Backlog"), POD_3=card("Done", "done"))
        out = self.claim("a=POD-1 add x")
        self.assertEqual(out, ["CLAIMED: POD-1 To Do -> In Progress, assigned to you",
                               "CLAIMED: POD-2 Backlog -> In Progress, assigned to you",
                               "LEFT: POD-3 (already under way or done)"])
        db = self.cards()
        self.assertEqual([(db[k]["status"], db[k]["who"]) for k in ("POD-1", "POD-2", "POD-3")],
                         [("In Progress", "me"), ("In Progress", "me"), ("Done", None)])
        self.assertEqual(self.claim("a=POD-1 add x"),
                         ["LEFT: POD-1, POD-2, POD-3 (already under way or done)"])  # again: nothing moves
        self.assertEqual(sorted(self.unclaim()), ["UNCLAIMED: POD-1 In Progress -> To Do, unassigned",
                                                  "UNCLAIMED: POD-2 In Progress -> Backlog, unassigned"])
        db = self.cards()
        self.assertEqual([(db[k]["status"], db[k]["who"]) for k in ("POD-1", "POD-2")], [("To Do", None), ("Backlog", None)])
        self.assertEqual(self.unclaim(), ["UNCLAIM: nothing claimed"])

    def test_a_card_of_someone_else_is_left_and_one_already_yours_keeps_you(self):
        self.cards(POD_1=card(who="Ana", subs=["POD-2"]), POD_2=card(who="me"))
        out = self.claim("a=POD-1")
        self.assertIn("WARN: POD-1 not claimed: it is assigned to Ana", out)
        self.assertIn("CLAIMED: POD-2 To Do -> In Progress", out)
        self.unclaim()
        self.assertEqual((self.cards()["POD-1"]["who"], self.cards()["POD-2"]["who"]), ("Ana", "me"))

    def test_someone_elses_card_under_way_is_named(self):
        self.cards(POD_1=card("In Progress", "indeterminate", who="Ana"))
        self.assertEqual(self.claim("a=POD-1"), ["WARN: POD-1 not claimed: it is assigned to Ana and is In Progress"])

    def test_a_start_that_names_a_transition_is_handed_back(self):
        self.write(CONFIG.replace("start: In Progress", "start: Start work"))
        self.cards(POD_1=card())
        self.assertEqual(self.claim("a=POD-1"), ["CLAIMED: POD-1 To Do -> In Progress, assigned to you"])
        self.assertEqual(self.unclaim(), ["UNCLAIMED: POD-1 In Progress -> To Do, unassigned"])

    def test_a_second_claim_still_knows_who_assigned_it(self):
        self.cards(POD_1=card())
        self.claim("a=POD-1")
        self.cards(POD_1=card(who="me"))  # moved back by hand
        self.claim("a=POD-1")
        self.unclaim()
        self.assertEqual(self.cards()["POD-1"], card())

    def test_a_claim_cut_short_before_the_move_is_handed_back(self):
        self.cards(POD_1=card(who="me"))
        with mock.patch.dict(os.environ, self.env):
            state_seed.seed_record("claims", f"{self.rec}/POD-1", {"item": "a", "tracker": "jira", "project": None,
                                                                   "from": "To Do", "to": "In Progress",
                                                                   "assigned": True})
        self.assertEqual(self.unclaim(), ["UNCLAIMED: POD-1 unassigned"])
        self.assertEqual(self.cards()["POD-1"], card())

    def test_a_subtask_that_is_an_item_of_its_own_is_not_its_parents(self):
        self.cards(POD_1=card(subs=["POD-2", "POD-3"]), POD_2=card(), POD_3=card())
        out = self.cfg("claim", "--record", str(self.rec), "--item=a=POD-1", "--apart=POD-3 plan it")
        self.assertNotIn("POD-3", out)
        self.claim("b=POD-2")  # a node now: its claim follows it
        self.assertEqual(self.held()["POD-2"]["item"], "b")

    def test_a_card_that_moved_on_is_not_taken_back(self):
        self.cards(POD_1=card(), POD_2=card())
        self.claim("a=POD-1", "b=POD-2")
        db = self.cards()
        db["POD-1"].update(status="In Review")
        self.db.write_text(json.dumps(db))
        self.assertEqual(self.unclaim("a"), ["LEFT: POD-1 is In Review now, not In Progress"])
        self.assertEqual(self.cards()["POD-1"]["status"], "In Review")
        self.assertEqual(list(self.held()), ["POD-2"])  # only that item's

    def test_a_card_that_fails_is_a_warning_and_the_rest_go_on(self):
        self.cards(POD_1={"down": True}, POD_2=card())
        out = self.claim("a=POD-1", "b=POD-2")
        self.assertIn("WARN: POD-1 not claimed: atl: POD-1 boom", out)
        self.assertIn("CLAIMED: POD-2 To Do -> In Progress, assigned to you", out)
        db = self.cards()
        db["POD-2"]["down"] = True
        self.db.write_text(json.dumps(db))
        self.assertEqual(self.unclaim(), ["WARN: POD-2 not handed back: atl: POD-2 boom"])
        self.assertEqual(list(self.held()), ["POD-2"])  # kept for another try

    def test_a_tracker_with_no_sync_is_never_written(self):
        self.write(CONFIG.replace("      sync: {assign: true, start: In Progress}\n", ""))
        self.assertEqual(self.claim("a=POD-1", "b=no ticket"),
                         ["CLAIM: OFF (no ticket whose tracker sets sync.start or sync.assign)"])
        self.assertEqual(self.held(), {})

    def test_a_github_issue_and_its_sub_issues(self):
        self.write("version: 1\ntask:\n  trackers:\n    - type: github\n      ticket_pattern: \"(?:#|/issues/)(\\\\d+)\"\n"
                   "      sync: {assign: true, start: In progress, project: o/1}\n")
        db = self.tmp / "gh.json"
        db.write_text(json.dumps({"7": {"status": "Todo", "who": []}, "8": {"status": "In review", "who": []},
                                  "9": {"status": "Todo", "who": []}}))
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "gh").write_text("#!/usr/bin/env python3\nimport atexit, json, os, sys, time\n" f"f = {str(db)!r}\n" r'''
while True:
    try:
        os.mkdir(f + ".lock"); break
    except FileExistsError:
        time.sleep(0.01)
atexit.register(os.rmdir, f + ".lock")
db, a = json.load(open(f)), sys.argv[1:]
u = "https://github.com/o/r/issues/"
def save(): json.dump(db, open(f, "w"))
if a[:2] == ["issue", "view"]:
    n = a[2]
    if a[4] == "url": print(u + n)
    else: print(json.dumps({"state": "OPEN", "url": u + n, "assignees": [{"login": w} for w in db[n]["who"]]}))
elif a[:2] == ["issue", "edit"]:
    db[a[2]]["who"] = ["jo"] if a[3] == "--add-assignee" else []; save()
elif a[0] == "api" and a[1] == "user": print("Jo")
elif a[0] == "api":
    api = "https://api.github.com/repos/"
    print(json.dumps([{"number": 8, "repository_url": api + "o/r"}, {"number": 9, "repository_url": api + "o/r"},
                      {"number": 5, "repository_url": api + "o/other"}] if "/7/" in a[1] else []))
elif a[:2] == ["repo", "view"]: print(json.dumps({"nameWithOwner": "o/r"}))
elif a[:2] == ["project", "view"]: print(json.dumps({"id": "P"}))
elif a[:2] == ["project", "item-list"]:
    print(json.dumps({"items": [{"id": "x", "content": {}}] * db.get("pad", 0) + [{"id": k, "status": v["status"], "content": {"url": u + k}} for k, v in db.items() if k != "pad" and not v.get("off")]}))
elif a[:2] == ["project", "field-list"]:
    print(json.dumps({"fields": [{"name": "Status", "id": "F", "options": [{"name": n, "id": n} for n in ("Todo", "In progress", "In review")]}]}))
elif a[:2] == ["project", "item-add"]: print(json.dumps({"id": a[a.index("--url") + 1].rsplit("/", 1)[1]}))
elif a[:2] == ["project", "item-edit"]:
    db[a[a.index("--id") + 1]]["status"] = a[a.index("--single-select-option-id") + 1]; save()
else: sys.exit("gh: unexpected " + " ".join(a))
''')
        (bin_ / "gh").chmod(0o755)
        self.env = {**self.env, "PATH": f"{bin_}{os.pathsep}{self.env['PATH']}"}
        self.assertEqual(self.claim("gh-7=#7 fix it"), ["CLAIMED: 7 Todo -> In progress, assigned to you",
                                                        "CLAIMED: 9 Todo -> In progress, assigned to you",
                                                        "LEFT: 8 (already under way or done)"])
        self.assertEqual(sorted(self.unclaim("gh-7")), ["UNCLAIMED: 7 In progress -> Todo, unassigned",
                                                        "UNCLAIMED: 9 In progress -> Todo, unassigned"])
        self.assertEqual(json.loads(db.read_text())["9"], {"status": "Todo", "who": []})
        # past the first 1000 cards the status is unknown: never moved
        db.write_text(json.dumps({"pad": 1000, "12": {"status": "In review", "who": [], "off": True}}))
        self.assertIn("WARN: 12 not claimed: it is not among the first", self.claim("gh-12=#12")[0])
        self.assertEqual(json.loads(db.read_text())["12"]["who"], [])


class Claiming:
    """A repo whose Jira tickets sync, for the campaign and fleet cases."""

    def tracker(self, **cards):
        self.db = self.tmp / "db.json"
        self.db.write_text(json.dumps({k.replace("_", "-"): v for k, v in cards.items()}))
        fake_atl(self.tmp / "claude-home", self.db)
        (self.repo / ".tempo").mkdir(exist_ok=True)
        (self.repo / ".tempo" / "config.yaml").write_text(CONFIG)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("TEMPO_CLAIM", None)
        self.env.pop("TEMPO_CLAIM", None)

    def statuses(self):
        return {k: v["status"] for k, v in json.loads(self.db.read_text()).items()}


@unittest.skipIf(tconf.SKIP, tconf.SKIP)
class CampaignClaims(Claiming, tcamp.Base):
    def run_(self, *argv, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = tcamp.tc.main([str(a) for a in argv])
        self.assertEqual(got or 0, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def begin(self):
        self.tracker(POD_1=card(subs=["POD-11"]), POD_11=card(), POD_2=card(), POD_3=card())
        plan = self.plan([tcamp.node("POD-1"), tcamp.node("POD-2"), tcamp.node("POD-3", flow="plan")],
                         [tcamp.edge("POD-1", "POD-2")])
        self.write_plan(plan)
        return self.run_("start", self.repo / ".tempo" / "campaigns" / "camp-1" / "plan.json")

    def test_a_no_sync_node_is_not_claimed(self):
        self.tracker(POD_1=card(subs=["POD-11"]), POD_11=card(), POD_2=card(subs=["POD-1", "POD-21"]), POD_21=card())
        self.write_plan(self.plan([tcamp.node("POD-1", request="POD-1 do the thing --no-sync"), tcamp.node("POD-2")]))
        self.run_("start", self.repo / ".tempo" / "campaigns" / "camp-1" / "plan.json")
        claimed = {"POD-1": "To Do", "POD-11": "To Do", "POD-2": "In Progress", "POD-21": "In Progress"}
        self.assertEqual(self.statuses(), claimed)
        self.run_("claim", "camp-1")
        self.assertEqual(self.statuses(), claimed)

    def test_start_claims_waiting_nodes_and_subtasks_and_a_plan_node_stays(self):
        out = self.begin()
        self.assertEqual(self.statuses(), {"POD-1": "In Progress", "POD-11": "In Progress", "POD-2": "In Progress",
                                           "POD-3": "To Do"})
        self.assertLess(out.index("CLAIMED: POD-2"), out.index("CAMPAIGN: camp-1 RUNNING"))
        self.assertIn("nothing to hand back", self.run_("unclaim", "camp-1"))
        self.assertIn("skip it or stop the campaign first", self.run_("unclaim", "camp-1", "POD-2", code=1))

    def test_a_skipped_node_is_handed_back_on_request(self):
        self.begin()
        out = self.run_("skip", "camp-1", "POD-2")
        self.assertIn("CLAIMED: POD-2 still in progress on the tracker; hand back with: unclaim camp-1 POD-2", out)
        self.assertEqual(self.statuses()["POD-2"], "In Progress")
        self.assertIn("UNCLAIMED: POD-2", self.run_("unclaim", "camp-1", "POD-2"))
        self.assertEqual((self.statuses()["POD-2"], self.statuses()["POD-1"]), ("To Do", "In Progress"))

    def test_done_work_is_never_handed_back(self):
        self.begin()
        def done(r):
            r["nodes"]["POD-1"]["status"] = "DONE"
        tcamp.tc.update("camp-1", done)
        new = self.plan([tcamp.node("POD-2"), tcamp.node("POD-3", flow="plan")])
        f = self.write_plan(new, "next.json") or self.repo / ".tempo" / "campaigns" / "camp-1" / "next.json"
        self.assertNotIn("CLAIMED", self.run_("replan", "camp-1", f))
        self.assertIn("nothing to hand back", self.run_("unclaim", "camp-1"))
        self.assertEqual(self.statuses()["POD-1"], "In Progress")

    def test_a_retry_claims_again_what_was_handed_back(self):
        self.begin()
        def failed(r):
            r["nodes"]["POD-1"]["status"] = "FAILED"
            r["state"] = "PARTIAL"
        tcamp.tc.update("camp-1", failed)
        self.run_("unclaim", "camp-1", "POD-1")
        self.assertEqual(self.statuses()["POD-11"], "To Do")
        self.assertIn("CLAIMED: POD-11", self.run_("retry", "camp-1", "POD-1"))

    def test_a_retry_a_resume_or_a_skip_claims_the_nodes_it_unblocks(self):
        for verb in (("retry", "camp-1", "POD-1"), ("resume", "camp-1", "POD-1", "--", "go"), ("skip", "camp-1", "POD-1")):
            with self.subTest(verb[0]):
                self.unblocks(verb)

    def unblocks(self, verb):
        if tcamp.tc.load("camp-1"):
            self.run_("stop", "camp-1")
            self.fleet_drop("POD-1")
        self.begin()
        self.fleet_set("POD-1", status="FAILED")

        def failed(r):
            r["nodes"]["POD-1"].update(status="FAILED", fleet_created=self.clock, started_at=self.clock)
            r["nodes"]["POD-2"].update(status="BLOCKED-BY", blocked_by="POD-1")
            r["state"] = "PARTIAL"
        tcamp.tc.update("camp-1", failed)
        self.run_("unclaim", "camp-1")
        self.assertEqual(self.statuses()["POD-2"], "To Do")
        self.run_(*verb)
        self.assertEqual(self.statuses()["POD-2"], "In Progress")

    def test_a_resume_of_an_ended_node_claims_again(self):
        self.begin()
        self.fleet_set("POD-1", status="FAILED")

        def failed(r):
            r["nodes"]["POD-1"].update(status="FAILED", fleet_created=self.clock, started_at=self.clock)
            r["state"] = "PARTIAL"
        tcamp.tc.update("camp-1", failed)
        self.run_("unclaim", "camp-1", "POD-1")
        self.assertEqual(self.statuses()["POD-1"], "To Do")
        self.run_("resume", "camp-1", "POD-1", "--", "go")
        self.assertEqual((self.statuses()["POD-1"], self.statuses()["POD-11"]), ("In Progress",) * 2)

    def test_a_replan_that_makes_a_plan_node_a_build_claims_it(self):
        self.begin()
        new = self.plan([tcamp.node("POD-1"), tcamp.node("POD-2"), tcamp.node("POD-3")], [tcamp.edge("POD-1", "POD-2")])
        self.write_plan(new, "next.json")
        self.run_("replan", "camp-1", self.repo / ".tempo" / "campaigns" / "camp-1" / "next.json")
        self.assertEqual(self.statuses()["POD-3"], "In Progress")

    def test_the_same_id_in_another_repo_has_its_own_claims(self):
        paths = {tcamp.tc.claims_path({"id": "camp-1", "repo": r}) for r in ("/a", "/b")}
        self.assertEqual(len(paths), 2)

    def test_a_stop_during_the_claim_starts_nothing(self):
        real = tcamp.tc.claim_nodes

        def claim(rec):
            real(rec)
            self.run_("stop", "camp-1")
        with mock.patch.object(tcamp.tc, "claim_nodes", claim), self.assertRaises(AssertionError) as e:
            self.begin()  # exit 1
        self.assertIn("nothing was started", str(e.exception))
        self.assertIn("hand back with: unclaim camp-1", str(e.exception))

    def test_a_slow_tracker_is_cut_off_with_its_children(self):
        with mock.patch.object(tcamp.tempo_procs, "CLAIM_MAX", 1):
            self.tracker(POD_1=card())
            self.db.with_name("db.json.lock").mkdir()  # the fake waits for ever
            got = tcamp.tempo_procs.tickets(self.repo, "claim", self.tmp / "c.json", "a=POD-1", again="claim x")
        self.assertEqual(got, ["WARN: claim of the tickets did not finish in 1 s; go on with: claim x"])

    def test_a_stopped_campaign_names_what_it_holds_and_a_resume_claims_again(self):
        self.begin()
        out = self.run_("stop", "camp-1")
        self.assertIn("CLAIMED: POD-1, POD-11, POD-2 still in progress on the tracker; hand back with: unclaim camp-1\n", out)
        self.run_("unclaim", "camp-1")
        self.assertEqual(set(self.statuses().values()), {"To Do"})
        self.run_("resume", "camp-1")
        self.assertEqual((self.statuses()["POD-1"], self.statuses()["POD-11"], self.statuses()["POD-2"]),
                         ("In Progress",) * 3)


@unittest.skipIf(tconf.SKIP, tconf.SKIP)
class FleetClaims(Claiming, tfleet.Base):
    def test_a_no_sync_item_is_not_claimed(self):
        self.tracker(POD_1=card(subs=["POD-11"]), POD_11=card(), POD_2=card(subs=["POD-1", "POD-21"]), POD_21=card())
        out = self.fleet("start", "POD-1", "--repo", self.repo, "--", "POD-1 add x --no-sync")
        self.assertNotIn("CLAIMED", out)
        self.assertEqual(set(self.statuses().values()), {"To Do"})
        self.fleet("stop", "POD-1")
        self.assertNotIn("CLAIMED", self.fleet("resume", "POD-1", "--", "go on"))
        self.fleet("stop", "POD-1")  # no supervisor is left to write the status back
        tfleet.tempo_fleet.update("POD-1", status="DONE")  # its PR is green, not merged: the ticket stays
        self.fleet("start", "POD-2", "--repo", self.repo, "--", "POD-2 add y")
        self.assertEqual(self.statuses(), {"POD-1": "To Do", "POD-11": "To Do",
                                           "POD-2": "In Progress", "POD-21": "In Progress"})
        self.assertEqual(tfleet.tempo_fleet.load("POD-1")["status"], "DONE")

    def test_start_claims_and_unclaim_hands_back_once_stopped(self):
        self.tracker(POD_1=card(subs=["POD-11"]), POD_11=card(), POD_2=card())
        self.assertIn("CLAIMED: POD-11", self.fleet("start", "POD-1", "--repo", self.repo, "--", "POD-1 add x"))
        self.assertEqual(self.statuses(), {"POD-1": "In Progress", "POD-11": "In Progress", "POD-2": "To Do"})
        self.assertEqual([r["key"] for r in tfleet.tempo_fleet.records()], ["POD-1"])
        self.assertIn("stop it first", self.fleet("unclaim", "POD-1", code=1))
        self.assertIn("hand back with: unclaim POD-1", self.fleet("stop", "POD-1"))
        self.fleet("unclaim", "POD-1")
        self.assertEqual(set(self.statuses().values()), {"To Do"})
        self.assertIn("CLAIMED: POD-11", self.fleet("resume", "POD-1", "--", "go on"))
        self.assertNotIn("CLAIMED", self.fleet("start", "POD-2", "--repo", self.repo, "--flow", "plan", "--", "POD-2 plan it"))


if __name__ == "__main__":
    unittest.main()
