"""Tests for the waiting list's record (tempo_asks.py), its alerts and the hook that shows it (hooks/prompt_list.py).

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
sys.path.insert(0, str(PLUGIN / "hooks"))
import state_seed  # noqa: E402
import prompt_list  # noqa: E402
import tempo_asks  # noqa: E402
import tempo_campaign  # noqa: E402
import tempo_ci  # noqa: E402
import tempo_dash  # noqa: E402
import tempo_notify  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

URL = "https://github.com/o/r/pull/{}"
GREEN = {"state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
         "checks": {"pass": 1, "fail": 0, "pending": 0, "skipping": 0}, "error": None}


class Asks(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "root"
        self.root.mkdir()
        state_seed.use(self, self.tmp / "cache")
        self.looks, self.sent = {}, []
        env = mock.patch.dict(os.environ, {"TEMPO_NOTIFY": "0", "CLAUDE_CODE_SESSION_ID": "s-1"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("TEMPO_FLEET", "CLAUDE_CODE_ENTRYPOINT"):
            os.environ.pop(name, None)
        self.notify = {**tempo_notify.FALLBACK, "stale_after_days": 3}
        for target, attr, value in (
                (tempo_dash, "LIVE_FILE", self.tmp / "cache" / "pr-live.json"),
                (tempo_dash, "LIVE_TTL", 0),
                (tempo_ci, "snapshot", lambda prs: {"prs": {u: self.looks.get(u, {"error": "offline"}) for _, u in prs}}),
                (tempo_notify, "settings_for", lambda repo: {"notify": self.notify, "error": None, "project": "p"}),
                (tempo_notify, "_off", lambda: False),
                (tempo_notify.channels, "active", lambda n: ["desktop"]),
                (tempo_notify.channels, "send", self.send)):
            patch = mock.patch.object(target, attr, value)
            patch.start()
            self.addCleanup(patch.stop)

    def send(self, channel, notify, msg):
        self.sent.append(f"{msg['title']}\n{msg['text']}")
        return {"ok": True, "final": True, "reason": None}

    def done(self, name, n, **state):
        return state_seed.seed_task(self.root / ".tempo", name, {
            "task": name, "stage": "DONE", "status": "DONE", "mode": "FULL", "waiting": None, "flow": "FEATURE",
            "prs": [{"url": URL.format(n), "state": "OPEN", "main": True, "checkout": None}], **state})

    def lines(self, check=True):
        with mock.patch.object(tempo_dash, "live", lambda targets, ttl=0: self.live(targets)):
            return tempo_dash.waiting_lines(tempo_dash.waiting(check=check))

    live = staticmethod(lambda targets, real=tempo_dash.live: real(targets, ttl=0))

    def due(self, later=0):
        """Bring the rows in line and send what is due, `later` seconds from now."""
        self.lines()
        now = time.time() + later
        with mock.patch.object(tempo_notify.time, "time", lambda: now):
            tempo_notify.asks_due(lambda line: None)

    def run_asks(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tempo_asks.main(list(argv))
        return code, out.getvalue()

    def test_a_merged_pr_leaves_the_list_and_a_conflicting_one_is_no_merge(self):
        self.done("T-1", 1)
        self.done("T-2", 2)
        self.looks = {URL.format(1): GREEN, URL.format(2): {**GREEN, "mergeable": "CONFLICTING"}}
        text = "\n".join(self.lines())
        self.assertIn(f"PR {URL.format(1)} waits on your merge", text)
        self.assertIn(f"PR {URL.format(2)} cannot merge: conflict  answer: /tempo:feature --onto T-2", text)
        self.looks[URL.format(1)] = {**GREEN, "state": "MERGED"}
        self.assertNotIn(URL.format(1), "\n".join(self.lines()))
        self.assertEqual([a["key"] for a in tempo_state.asks()], [f"pr|{URL.format(2)}"])

    def test_a_pr_github_does_not_answer_for_stays_and_says_so(self):
        self.done("T-1", 1)
        self.assertIn("GitHub was not read", self.lines()[0])
        self.due()
        self.assertEqual(self.sent, [])  # nobody is called to merge what may be merged

    def test_of_a_linked_stack_only_the_top_is_listed(self):
        self.done("T-1", 1)
        self.done("T-2", 2, linked=True, below=[{"branch": "b1", "head": "x", "url": URL.format(1)}])
        self.done("T-3", 3, below=[{"branch": "b2", "head": "x", "url": URL.format(2)}])  # GitHub could not link it
        self.looks = {URL.format(n): GREEN for n in (1, 2, 3)}
        [line] = self.lines()
        self.assertIn(f"PR {URL.format(2)} waits on your merge; one GitHub stack: it merges the 1 below it too", line)

    def campaign(self, d, **state):
        plan = {"version": 1, "id": "camp-1", "title": "Demo", "repo": str(self.root), "source": {"kind": "pasted", "ref": None},
                "backend": None, "edges": [], "nodes": [{"id": "A", "key": "T-1", "ticket": None, "title": "x", "flow": "feature",
                                                        "lane": "S", "heavy": False, "request": "x", "decided": [], "questions": []}]}
        settings = tempo_campaign.merge_settings({})
        rec = tempo_campaign.new_record(plan, str(self.root / "plan.json"), str(self.root), settings, 3, tempo_campaign.analyze(plan, settings))
        rec.update({"state": "RUNNING", **state})
        rec["nodes"]["A"].update(status="DONE", task="T-1", task_dir=str(d), prs=[{"url": URL.format(1), "state": "OPEN", "ci": "green"}])
        tempo_campaign._save(rec)
        return rec

    def test_the_pr_of_a_campaign_that_ended_stays_until_it_is_closed_for_good(self):
        self.campaign(self.done("T-1", 1))
        self.looks = {URL.format(1): GREEN}
        self.assertIn("WAITS: A-1 campaign camp-1/A", self.lines()[0])
        for ago, where in ((0, "campaign camp-1/A"), (25 * 3600, "root/T-1")):  # the campaign lists it for a day
            tempo_state.change_record("campaign", "camp-1", lambda r: r.update(state="DONE", ended=time.time() - ago))
            [line] = self.lines()
            self.assertIn(f"WAITS: A-1 {where}", line)
        for part in ("open_prs", "live_cache"):  # its folder, or the PRs, cannot be read: nothing was settled
            with mock.patch.object(tempo_dash, part, side_effect=[RuntimeError("x")] if part == "open_prs" else [{}, RuntimeError("x"), {}]):
                self.lines(check=False)
            self.assertEqual([a["id"] for a in tempo_state.asks()], ["A-1"])
        self.assertEqual(self.run_asks("close", "A-1", "--why", "parked")[0], 0)
        self.due(10)
        self.due(300 * 60)
        self.assertEqual((tempo_state.asks(), self.sent), ([], []))

    def test_a_second_cap_is_alerted_again(self):
        d = self.done("T-1", 1)
        self.looks = {URL.format(1): {**GREEN, "state": "MERGED"}}
        for usd in (5, 9):
            self.campaign(d, state="CAPPED", reason=f"max_usd {usd}")
            tempo_state.change_record("campaign", "camp-1", lambda r: r["settings"].update(max_usd=usd))
            self.due()
        self.assertEqual(len(self.sent), 2, self.sent)

    def test_a_conflict_of_a_campaign_is_its_sessions(self):
        self.campaign(self.done("T-1", 1))
        self.looks = {URL.format(1): {**GREEN, "mergeable": "CONFLICTING"}}
        tempo_state.change_record("watcher", "campaign:camp-1", lambda w: w.update(session="s-9", pid=os.getpid(), beat=time.time()))
        [_, line] = self.lines()
        self.assertTrue(line.startswith("SESSION: "), line)
        self.assertIn("/tempo:campaign retry camp-1 A --rebuild", line)
        tempo_state.forget_record("watcher", "campaign:camp-1")
        self.assertTrue(self.lines()[0].startswith("WAITS: "))  # nobody watches: it is the person's again

    def test_a_task_wait_is_a_row_from_its_write_to_its_answer(self):
        d = state_seed.seed_task(self.root / ".tempo", "T-1", {"task": "T-1", "stage": "SPEC", "status": "RUNNING"})
        wait = lambda seq: tempo_state.change(d, lambda st: st.update(status="WAITING-ON-JORGE", waiting="esc-1.md", wait_seq=seq))  # noqa: E731
        wait(1)
        [first] = tempo_state.asks()
        self.assertEqual((first["source"], first["seq"], first["dir"]), ("task", 1, str(d)))
        self.assertIn(f"WAITS: {first['id']} root/T-1", self.lines()[0])
        tempo_state.change(d, lambda st: st.update(status="RUNNING", waiting=None))
        self.assertEqual(tempo_state.asks(), [])
        wait(2)
        self.assertEqual([a["seq"] for a in tempo_state.asks()], [2])
        shutil.rmtree(d)
        self.assertEqual(tempo_state.asks(), [])

    def test_a_question_of_the_session_is_kept_until_it_is_answered(self):
        code, out = self.run_asks("add", "--kind", "scope", "--text", "Leave B out?", "--campaign", "c-1", "--node", "B", "--recommend",
                                  "yes", "--repo", str(self.root))
        ident = out.split()[1]
        self.assertEqual((code, out.splitlines()[0]), (0, f"ASK: {ident}  Leave B out?"))
        again = ("add", "--kind", "scope", "--text", "Which  colour?", "--campaign", "c-1", "--node", "B")
        self.run_asks(*again)
        self.run_asks(*again)
        first, second = self.lines()  # another question of the same kind on the same node replaces nothing
        self.assertIn(f"WAITS: {ident} campaign c-1/B", first)
        self.assertIn("Which colour?", second)
        self.due()
        for a in tempo_state.asks():
            self.assertEqual(self.run_asks("close", a["id"], "--answer", "yes")[0], 0)
        self.assertEqual(self.lines(), ["WAITS: nothing waits on you"])
        self.run_asks(*again)  # asked anew: told anew
        self.due(60)
        self.assertEqual(len(self.sent), 2, self.sent)

    def test_a_question_about_a_pr_closes_when_it_merged(self):
        self.run_asks("add", "--kind", "merge", "--text", "Merge it?", "--pr", URL.format(5), "--repo", str(self.root))
        self.looks = {URL.format(5): {**GREEN, "state": "MERGED"}}
        self.assertEqual(self.lines(), ["WAITS: nothing waits on you"])
        self.assertEqual(tempo_state.asks(), [])

    def test_close_refuses_a_wait_and_takes_a_pr_off_the_list_for_good(self):
        d = state_seed.seed_task(self.root / ".tempo", "T-1", {"task": "T-1", "stage": "SPEC", "status": "RUNNING"})
        tempo_state.change(d, lambda st: st.update(status="WAITING-ON-JORGE", waiting="esc-1.md", wait_seq=1))
        self.done("T-2", 2)
        self.looks = {URL.format(2): GREEN}
        self.lines()
        wait, pr = tempo_state.asks()
        self.assertEqual(self.run_asks("close", wait["id"])[0], 1)
        self.assertEqual(self.run_asks("close", pr["id"], "--why", "parked")[0], 0)
        self.assertEqual(len(self.lines()), 1)

    def test_check_names_the_pr_that_is_still_open(self):
        self.done("T-1", 1)
        self.done("T-2", 2)
        self.looks = {URL.format(1): {**GREEN, "state": "MERGED"}, URL.format(2): GREEN}
        _, out = self.run_asks("check", "--repo", str(self.root))
        self.assertEqual(out.splitlines(), [f"OPEN: {URL.format(2)}  T-2  not merged", "CHECK: 1 of 2 recorded PRs still open"])

    def test_one_alert_per_item_then_its_reminder_and_none_once_it_merged(self):
        self.done("T-1", 1)
        self.looks = {URL.format(1): GREEN}
        self.due()
        self.due(60)
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertIn("1 thing waits on you", self.sent[0])
        self.due(241 * 60)
        self.due(242 * 60)
        self.assertEqual(len(self.sent), 2)
        self.done("T-2", 2)
        self.looks[URL.format(2)] = GREEN
        self.due(250 * 60)
        self.looks[URL.format(2)] = {**GREEN, "state": "MERGED"}
        self.due(1000 * 60)
        self.assertEqual(len(self.sent), 3)

    def test_a_need_that_comes_back_later_is_alerted_again(self):
        row = {"key": "campaign|c|A|closed-pr|", "source": "campaign", "kind": "closed-pr", "item": {"where": "campaign c/A", "what": "x"}}
        for back, alerts in ((0, 1), (60, 1), (tempo_state.ASK_FLAP_S + 60, 2)):
            with mock.patch.object(tempo_state.time, "time", lambda now=time.time() + back: now):
                tempo_state.put_asks([row])
                tempo_notify.asks_due(lambda line: None)
            self.assertEqual(len(self.sent), alerts, back)
            tempo_state.change_ask(row["key"], lambda value, state: "CLOSED")

    def test_a_pr_that_can_merge_again_is_alerted_however_old_its_task_is(self):
        row = {"key": "pr|" + URL.format(1), "source": "pr", "kind": "merge", "item": {"where": "root/T-1", "what": "x"},
               "asked": time.time() - 5 * 86400}
        tempo_state.put_asks([row])
        tempo_state.change_ask(row["key"], lambda value, state: "CLOSED")
        with mock.patch.object(tempo_state, "ASK_FLAP_S", -1):
            tempo_state.put_asks([row])
        tempo_notify.asks_due(lambda line: None)
        self.assertEqual(len(self.sent), 1)

    def test_a_child_whose_parent_was_stopped_alerts_nobody(self):
        root, state = self.root / ".tempo", {"stage": "BUILD", "mode": "FULL", "waiting": None, "prs": []}
        kid = state_seed.seed_task(root, "T-9", {**state, "task": "T-9", "status": "RUNNING", "flow": "FEATURE", "parent": str(root / "T-8")})
        for status, waits in (("ABORTED", 0), ("RUNNING", 1)):
            top = state_seed.seed_task(root, "T-8", {**state, "task": "T-8", "status": status, "flow": "WORKSPACE",
                                                     "children": {"web": {"folder": str(kid)}}})
            with mock.patch.object(tempo_dash, "owned", lambda: ({}, {str(kid), str(top)})):
                self.due()
            self.assertEqual((len(tempo_state.asks()), len(self.sent)), (waits, waits), status)

    def test_a_failed_alert_is_tried_again_at_the_next_reminder(self):
        self.done("T-1", 1)
        self.looks = {URL.format(1): GREEN}
        with mock.patch.object(tempo_notify.channels, "send", lambda *a: {"ok": False, "final": False, "reason": "offline"}):
            for minute in (0, 5, 10, 15):
                self.due(minute * 60)
        self.due(20 * 60)
        self.assertEqual(self.sent, [])
        self.due(241 * 60)
        self.due(600 * 60)
        self.assertEqual(len(self.sent), 1)

    def test_what_fleet_told_is_reminded_and_a_session_that_ended_is_alerted(self):
        for key, kind in (("fleet|K|1|BLOCKED", "blocked"), ("gone|d|1", "gone")):
            tempo_state.put_asks([{"key": key, "source": key.split("|")[0], "kind": kind, "item": {"where": kind, "what": "x"}}])
        now = time.time()
        told = []
        for minute in (0, 14, 16, 17, 61):
            with mock.patch.object(tempo_notify.time, "time", lambda: now + minute * 60):
                before = len(self.sent)
                tempo_notify.asks_due(lambda line: None)
                told.append(["blocked" in s for s in self.sent[before:]])
        self.assertEqual(told, [[False], [], [True], [], [True]])
        with mock.patch.dict(os.environ, {"TEMPO_FLEET_NOTIFY": "0"}), mock.patch.object(tempo_notify.time, "time", lambda: now + 241 * 60):
            tempo_notify.asks_due(lambda line: None)
        self.assertNotIn("blocked", self.sent[-1])

    def test_whose_question_it_is(self):
        def esc(n, kind, recommend="(a), because it is smaller.", context="", header="Raised by: architect", critical="", a="keep it", ask="Which?"):
            for old in self.tmp.glob("esc-*.md"):
                if int(old.stem[4:]) >= n:
                    old.unlink()
            p = self.tmp / f"esc-{n}.md"
            p.write_text(f"# Escalation\n{header}\n\n## 1 Question\n{ask}\n\n## 2 Kind\n{kind}\n{critical and 'Critical: ' + critical}\n\n"
                         f"## 3 Context\n{context}\n\n## 4 Options\n- (a) {a}\n- (b) leave it\n\n## 5 Recommendation\n{recommend}\n")
            return str(p)

        def code(*a, refused=None, **kw):
            return (tempo_asks.critical(esc(*a, **kw), refused) or (None,))[0]
        for kind in ("BEHAVIOUR-CHANGE", "OUT-OF-ORDER-DECISION", "CI-STUCK", "COSTLY", "HARD-TO-UNDO", "ASK", "AUDIT", "REPRO-TEST", "CHILD-STOPPED"):
            self.assertEqual((code(1, kind), code(1, kind, critical="NO"), code(1, kind, critical="DATA")),
                             ("NO-RECOMMENDATION", None, "DATA"), kind)
        self.assertEqual(code(1, "AUDIT", critical="NO", a="accept the branch as it is"), "HIGH")
        self.assertEqual(code(1, "BEHAVIOUR-CHANGE", refused="no"), "NO-RECOMMENDATION")
        self.assertEqual(code(1, "CI-STUCK", recommend="NIL"), "NO-RECOMMENDATION")
        self.assertEqual((code(1, "GATE-PR"), code(1, "MISSING-SOURCE"), code(1, "NO-REPRO")), ("HIGH", "SOURCE", "SOURCE"))
        for mark in ("DATA: rows", "data", "`DATA`", "**DATA**"):
            self.assertEqual(code(1, "BEHAVIOUR-CHANGE", critical=mark), "DATA", mark)
        for mark in ("no", "**NO**", "", "maybe", "NO | DATA"):  # what cannot be read is a person's
            self.assertEqual(code(1, "BEHAVIOUR-CHANGE", critical=mark or "(none)"), None if "no" in mark.lower() and "|" not in mark else "NO-RECOMMENDATION", mark)
        # a recommendation that names no option is none, however it says so; one that names it in any way is judged
        for said in ("None", "- NIL \u2014 nothing favours one", "No recommendation: both are equal.", "No recommendation: (a) and (b) are equal.", "I cannot recommend one", "Ask."):
            self.assertEqual(code(1, "ASK", critical="NO", recommend=said), "NO-RECOMMENDATION", said)
        for said in ("(a)", "Option a, because it is simpler", "**a**, because", "a because it is simpler", "a - it is simpler", "Take (a).", "(b) is slower, so (a)"):
            self.assertEqual(code(1, "ASK", critical="NO", recommend=said, a="Delete every old row"), "DATA", said)
        self.assertIsNone(code(2, "FIX-CHAIN", critical="NO", a="re-spec the area", context="F-2 MEDIUM, no HIGH finding is open"))
        # an open HIGH finding: only another round or a re-spec goes without a person
        for a, want in (("one extension round", None), ("re-spec that area", None), ("Go on with F-1 left open and listed in the PR", "HIGH"),
                        ("Stop fixing, continue to QA with F-1 noted", "HIGH"), ("Go on to QA and open pull request with F-1 listed", "HIGH")):
            self.assertEqual(code(1, "LOOP-LIMIT", critical="NO", a=a, context="F-1 HIGH: token leak; round 3 failed"), want, a)
        # the reason for another round may name what is wrong now
        self.assertIsNone(code(1, "LOOP-LIMIT", critical="NO", a="one extension round", context="F-1 HIGH: token leak",
                               recommend="(a), because F-1 leaves AC-1 unmet and a HIGH finding must not ship."))
        self.assertEqual(code(1, "LOOP-LIMIT", critical="NO", a="one extension round", context="F-1 HIGH: token leak", recommend="(a), and leave F-1 open."), "HIGH")
        esc(1, "CI-STUCK")
        self.assertEqual(code(2, "CI-STUCK", critical="NO"), "NO-RECOMMENDATION")  # its recommendation was taken once
        # what the recommended choice does, whatever the file claims
        for want, a in (("DATA", "delete the old rows"), ("DATA", "migrate the production database"), ("SECRETS", "ask for the API key"),
                        ("ACCESS", "open the export without a login"), ("SCOPE", "drop AC-3"), ("HIGH", "ship F-1 (HIGH) as a known risk"),
                        ("SOURCE", "use a stand-in icon"), (None, "add a column; no row is lost"), (None, "remove the unused helper")):
            self.assertEqual(code(1, "HARD-TO-UNDO", critical="NO", a=a), want, a)
        self.assertEqual(code(1, "FIX-CHAIN", context="a DATA risk stays", critical="NO"), "DATA")
        spec = self.tmp / "spec.md"
        for want, line in (  # no COSTLY marker on any of them
                ("DATA", "What about the old invoices? Options: (a) delete all old customer rows (b) keep them. Recommended: a, because it is simplest."),
                ("ACCESS", "Who reads? Options: (a) anyone without login can read all invoices (b) admins. Recommended: (a)."),
                ("SCOPE", "Which repos? Options: (a) drop the web repo from scope (b) both. **Recommended:** a."),
                ("DATA", "Which?\n  - (a) delete every old row\n  - (b) keep\n  Recommended: option a"),
                ("DATA", "Which? Options: (a) x (b) y. Recommended: a\n2. D-2: Which? Options: (a) delete all rows (b) keep. Recommended: a"),
                ("NO-RECOMMENDATION", "Which? Options: (a) x (b) y."), ("NO-RECOMMENDATION", "Which? Options: (a) x (b) y. Recommended: none."),
                ("NO-RECOMMENDATION", "Which? Options: (a) x (b) y. **Recommended:** NIL"),
                (None, "Which? Options: (a) delete all old rows (b) keep them. Recommended: b, because a reader may remain.")):
            spec.write_text(f"# Spec\n\n## 1 Assumptions and open decisions\n- D-1: {line}\n")
            self.assertEqual((tempo_asks.critical(spec) or (None,))[0], want, line)
        # only the recommended option goes without a person
        spec.write_text("# Spec\n\n## 1 Assumptions and open decisions\n- D-1: Which name? Options: (a) total (b) sum. Recommended: a.\n"
                        "- D-2: Which side? Options: (a) left (b) right. Recommended: b.\n")
        kept = esc(1, "ASK", critical="NO", a="keep them")
        Path(kept).write_text(Path(kept).read_text().replace("leave it", "delete all old rows"))
        for file, words, question, fits in (
                (kept, "(a) keep them", "", True), (kept, "yes", "", True), (kept, "(b) delete all old rows", "", False), (kept, "option b", "", False),
                (kept, "delete all old rows", "", False), (spec, "(a)", "D-1: Which name?", True), (spec, "(a)", "Which side?", False),
                (spec, "(a)", "", False), (spec, "D-1: a, D-2: b", "", True), (spec, "D-1: a, D-2: a", "", False), (spec, "as recommended", "", True)):
            self.assertEqual(tempo_asks.not_recommended(file, words, question) is None, fits, (words, question))
        gate = esc(1, "GATE-SPEC", critical="NO", a="approve")  # the options of the esc file are not those of D-2
        for words, question, fits in (("(b)", "D-2: Which side?", True), ("(b)", "", False), ("(a), D-2: a", "", False), ("(a), D-2: b", "", True)):
            self.assertEqual(tempo_asks.not_recommended(gate, words, question) is None, fits, (words, question))
        # one escalation with several questions: each is read and held to its own recommendation
        several = Path(esc(1, "COSTLY", critical="NO", recommend="D-1: a, because it is shorter.\nD-2: b, because D-1 needs it."))
        several.write_text(several.read_text().replace("- (a) keep it\n- (b) leave it", "- D-1: Which name?\n  - (a) total\n  - (b) sum\n- D-2: Which side?\n  - (a) left\n  - (b) right"))
        self.assertIsNone(tempo_asks.critical(several))
        for words, question, fits in (("D-1: a, D-2: b", "", True), ("D-1: b, D-2: a", "", False), ("yes", "", True), ("(b)", "D-2: Which side?", True), ("(b)", "D-1: Which name?", False)):
            self.assertEqual(tempo_asks.not_recommended(several, words, question) is None, fits, (words, question))
        several.write_text(several.read_text().replace("D-2: b, because D-1 needs it.", "D-2: NIL"))
        self.assertEqual((tempo_asks.critical(several) or (None,))[0], "NO-RECOMMENDATION")
        (self.tmp / "plan.md").write_text("# Plan\n\n## 7 Open decisions\n- D-1: Which name? Options: (a) x (b) y. Recommended: a.\n")
        self.assertEqual(tempo_asks.audience(str(self.tmp / "plan.md")), "session")
        (self.tmp / "plan.md").write_text("# Plan\n\n## 7 Open decisions\n- D-1: Which name? Recommended: NIL\n")
        self.assertEqual(tempo_asks.audience(str(self.tmp / "plan.md")), "person")
        self.assertEqual(tempo_asks.audience(str(self.tmp / "esc-9.md")), "person")  # it cannot be read

    def test_an_export_loads_again_after_the_person_wrote_and_more_was_asked(self):
        self.run_asks("add", "--kind", "scope", "--text", "one?", "--repo", str(self.root))
        self.prompt("hi")
        out = str(self.tmp / "e.jsonl")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tempo_state.main(["db", "export", out]), 0)
            self.prompt("hi", away=7200)
            self.assertEqual(tempo_state.main(["db", "load", out]), 0)

    # ---------- the hook ----------

    def prompt(self, text, away=None):
        if away is not None:
            with tempo_state._backend().write() as db:
                tempo_state._set_attr(db, tempo_state._machine(db), "person_at", tempo_state.tempo_db.utc_text(time.time() - away))
        out = io.StringIO()
        payload = json.dumps({"prompt": text, "cwd": str(self.root), "session_id": "s-1"})
        with mock.patch.object(sys, "stdin", io.StringIO(payload)), contextlib.redirect_stdout(out):
            prompt_list.main()
        got = json.loads(out.getvalue() or "{}")
        return got.get("systemMessage", ""), got.get("hookSpecificOutput", {}).get("additionalContext", "")

    def test_the_list_comes_back_in_full_when_the_person_does(self):
        self.done("T-1", 1)
        self.looks = {URL.format(1): GREEN}
        self.lines()
        self.assertEqual(self.prompt("hi", away=120), ("", ""))
        shown, context = self.prompt("hi", away=7200)
        self.assertIn("1 thing waits on you\nWAITS: A-1 root/T-1", shown)
        self.assertIn("A-1", context)
        self.assertEqual(self.prompt("and now?"), ("", ""))  # once
        with mock.patch.object(tempo_dash, "waiting", lambda check: time.sleep(0.2)), mock.patch.object(prompt_list, "LIST_S", 0.01):
            self.assertIn("A-1 root/T-1", self.prompt("hi", away=7200)[0])  # too slow: the stored rows
        with mock.patch.object(tempo_asks, "rows", lambda found: []):
            self.assertIn("A-1 root/T-1", self.prompt("hi", away=7200)[0])  # the fresh list is used
        with mock.patch.dict(os.environ, {"TEMPO_FLEET": "K"}):
            self.assertEqual(self.prompt("hi", away=7200), ("", ""))

    def test_all_merged_with_one_open_is_checked_first(self):
        self.done("T-1", 1)
        self.assertEqual(self.prompt("go on"), ("", ""))
        _, context = self.prompt("ok, all merged")
        self.assertIn(URL.format(1), context)
        self.assertIn("tempo_asks.py check --repo", context)

    def test_the_session_is_told_what_it_asked(self):
        self.run_asks("add", "--kind", "scope", "--text", "Leave B out?", "--repo", str(self.root))
        self.assertIn("you asked A-1: Leave B out?", self.prompt("yes")[1])


if __name__ == "__main__":
    unittest.main()
