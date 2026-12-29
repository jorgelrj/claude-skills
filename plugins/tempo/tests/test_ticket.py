"""Tests for the ticket ledger (tempo_ticket.py) and `claim --more` (#162).

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
CHECK = PLUGIN / "skills" / "document-standard" / "scripts" / "check_doc.py"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-ticket-test-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / ".tempo"
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "0", "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks")}

    def run_script(self, script, *args, code=0):
        r = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def tk(self, cmd, *args, code=0):
        return self.run_script("tempo_ticket.py", cmd, self.root, "AV-1", *args, code=code)

    def ledger(self):
        self.tk("init", "--title", "Big ticket", "--tracker", "jira")
        self.tk("add", "--kind", "STORY", "--card", "AV-2", "--text", "export button")
        self.tk("add", "--kind", "CRITERION", "--card", "AV-2", "--text", "exports a csv")
        self.tk("add", "--kind", "STORY", "--card", "AV-3", "--text", "import button")
        self.tk("add", "--kind", "DEPENDENCY", "--owner", "billing team", "--state", "ELSEWHERE", "--text", "billing api v2")
        self.tk("add", "--kind", "STEP", "--text", "comment the release version")


class Ledger(Base):
    def test_init_once_and_it_passes_the_document_checker(self):
        self.ledger()
        self.assertIn("EXISTS", self.tk("init", "--title", "again", code=3))
        f = self.root / "tickets" / "AV-1" / "ledger.md"
        r = subprocess.run([sys.executable, str(CHECK), str(f)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("L-05 | STEP | - | OPEN", f.read_text())

    def test_a_ledger_with_nothing_in_it_passes_too(self):
        self.tk("init", "--title", "Empty")
        r = subprocess.run([sys.executable, str(CHECK), str(self.root / "tickets" / "AV-1" / "ledger.md")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_closing_line_says_whether_the_whole_ticket_is_finished(self):
        self.ledger()  # its L-04 is ELSEWHERE: owned by someone else is left, not finished
        for n in (1, 2, 3):
            self.tk("set", f"L-0{n}", "--state", "DONE")
        self.assertEqual(self.tk("show", "--summary"), "Ticket AV-1: not finished, 2 of 5 left: L-04 billing api v2 (ELSEWHERE); "
                                                       "L-05 comment the release version\n")
        for n in (4, 5):
            self.tk("set", f"L-0{n}", "--state", "DONE")
        self.assertEqual(self.tk("show", "--summary"), "Ticket AV-1: finished\n")

    def test_show_says_what_is_left_with_owners(self):
        self.ledger()
        self.tk("set", "L-01", "--state", "DONE", "--task", "AV-1", "--pr", "https://x.test/pull/1")
        out = self.tk("show")
        self.assertIn("LEDGER: AV-1 1 of 5 done", out)
        self.assertNotIn("L-01 STORY", out)
        self.assertIn("LEFT: L-04 DEPENDENCY ELSEWHERE · owner billing team", out)
        self.assertIn("LEFT: L-02 CRITERION OPEN [AV-2]", out)
        data = json.loads(self.tk("show", "--json"))
        self.assertEqual(data["items"][0]["by"], "AV-1 https://x.test/pull/1")

    def test_the_ledger_is_written_only_by_the_holder_of_its_lease(self):
        self.tk("init", "--title", "T")
        folder = self.root / "tickets" / "AV-1"
        args = [sys.executable, str(SCRIPTS / "tempo_ticket.py"), "add", str(self.root), "AV-1", "--kind", "STEP",
                "--text", "after"]
        with mock.patch.dict(os.environ, self.env), tempo_state.lease(f"ledger:{tempo_procs.tag(folder)}"):
            add = subprocess.Popen(args, env=self.env, stdout=subprocess.DEVNULL)
            self.addCleanup(add.kill)
            with self.assertRaises(subprocess.TimeoutExpired):
                add.wait(timeout=2)
        self.assertEqual(add.wait(timeout=60), 0)
        self.assertIn("after", (folder / "ledger.md").read_text())

    def test_show_without_a_ledger_is_nil(self):
        self.assertIn("NIL", self.tk("show", code=3))

    def test_pipes_and_newlines_in_text_stay_one_item(self):
        self.tk("init", "--title", "T | x\ny")
        self.tk("add", "--kind", "STEP", "--text", "a | b\nc")
        out = self.tk("show")
        self.assertIn("a / b c", out)
        self.assertEqual(json.loads(self.tk("show", "--json"))["title"], "T / x y")

    def test_set_refuses_an_unknown_item_or_state(self):
        self.ledger()
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ticket.py"), "set", str(self.root), "AV-1", "L-99", "--state", "DONE"],
                           capture_output=True, text=True, env=self.env)
        self.assertNotEqual(r.returncode, 0)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ticket.py"), "set", str(self.root), "AV-1", "L-01", "--state", "FINISHED"],
                           capture_output=True, text=True, env=self.env)
        self.assertNotEqual(r.returncode, 0)

    def test_a_key_cannot_leave_the_tickets_folder(self):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ticket.py"), "init", str(self.root), "../x", "--title", "t"],
                           capture_output=True, text=True, env=self.env)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.root / "x").exists())


class Cards(Base):
    def test_a_card_is_ready_only_when_all_its_items_are_done(self):
        self.ledger()
        self.tk("set", "L-01", "--state", "DONE")
        out = self.tk("cards")
        self.assertIn("HOLD: AV-2 1 item(s) not done: L-02", out)
        self.tk("set", "L-02", "--state", "PARTLY")
        self.assertIn("HOLD: AV-2", self.tk("cards"))
        self.tk("set", "L-02", "--state", "DONE")
        out = self.tk("cards")
        self.assertIn("READY: AV-2 all 2 item(s) done", out)
        self.assertIn("HOLD: AV-3", out)

    def test_a_blocked_or_elsewhere_item_holds_its_card(self):
        self.ledger()
        self.tk("add", "--kind", "DEPENDENCY", "--card", "AV-3", "--owner", "ops", "--state", "ELSEWHERE", "--text", "queue")
        self.tk("set", "L-03", "--state", "DONE")
        self.assertIn("HOLD: AV-3 1 item(s) not done: L-06", self.tk("cards"))

    def test_the_ticket_is_ready_only_when_the_whole_ledger_is(self):
        self.ledger()
        for n in range(1, 6):
            self.tk("set", f"L-{n:02d}", "--state", "DONE")
            if n < 5:
                self.assertIn(f"HOLD: AV-1 {5 - n} item(s)", self.tk("cards"))
        self.assertIn("READY: AV-1 all 5 item(s) done", self.tk("cards"))

    def test_a_moved_card_is_not_ready_again_for_that_event(self):
        self.ledger()
        for n in (1, 2):
            self.tk("set", f"L-{n:02d}", "--state", "DONE")
        self.tk("moved", "--card", "AV-2", "--event", "pr")
        self.tk("moved", "--card", "AV-2", "--event", "pr")  # twice is one line
        self.assertIn("MOVED: AV-2 already moved on pr", self.tk("cards", "--event", "pr"))
        self.assertIn("READY: AV-2", self.tk("cards", "--event", "merged"))
        self.assertEqual((self.root / "tickets" / "AV-1" / "ledger.md").read_text().count("AV-2 | pr |"), 1)


class NoItems(Base):
    def test_an_empty_ledger_holds_the_ticket(self):
        self.tk("init", "--title", "x")
        self.assertIn("HOLD: AV-1 no items", self.tk("cards"))
        self.assertNotIn("READY", self.tk("cards"))

    def test_a_child_card_no_item_names_is_reported_and_held(self):
        self.ledger()
        out = self.tk("cards", "--card", "AV-9")
        self.assertIn("HOLD: AV-9 no items", out)
        self.assertNotIn("READY: AV-9", out)

    def test_a_named_card_the_ledger_has_is_not_listed_twice(self):
        self.ledger()
        self.assertEqual(self.tk("cards", "--card", "AV-2").count("AV-2 "), 1)


class Moved(Base):
    def fail(self, *args):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ticket.py"), *map(str, args)], capture_output=True, text=True, env=self.env)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        return r.stderr

    def test_moved_refuses_a_card_with_no_items_or_not_ready(self):
        self.ledger()
        self.assertIn("no items", self.fail("moved", self.root, "AV-1", "--card", "AV-9", "--event", "pr"))
        self.assertIn("not READY", self.fail("moved", self.root, "AV-1", "--card", "AV-3", "--event", "pr"))
        self.assertNotIn("AV-3 | pr |", (self.root / "tickets" / "AV-1" / "ledger.md").read_text())

    def test_moved_takes_a_ready_card(self):
        self.ledger()
        self.tk("set", "L-03", "--state", "DONE")
        self.assertIn("MOVED: AV-3 pr", self.tk("moved", "--card", "AV-3", "--event", "pr"))

    def test_blank_card_names_are_refused(self):
        self.ledger()
        self.assertIn("blank", self.fail("cards", self.root, "AV-1", "--card", " "))
        self.assertIn("blank", self.fail("moved", self.root, "AV-1", "--card", " ", "--event", "pr"))


class Claim(Base):
    def claim(self, *extra):
        return self.run_script("tempo_state.py", "claim", self.root, "--id", "AV-1", *extra, code=0)

    def finish(self, tid):
        state_seed.seed_task(self.root, tid, {})

    def test_without_more_a_second_claim_is_still_exists(self):
        self.claim()
        self.finish("AV-1")
        self.assertIn("--more", self.run_script("tempo_state.py", "claim", self.root, "--id", "AV-1", code=3))

    def test_more_claims_the_next_free_suffix(self):
        self.assertIn("TASK: AV-1 ", self.claim("--more"))
        self.finish("AV-1")
        self.assertIn("TASK: AV-1-2 ", self.claim("--more"))
        self.finish("AV-1-2")
        self.assertIn("TASK: AV-1-3 ", self.claim("--more"))
        self.assertTrue((self.root / "AV-1-3" / ".task").exists())

    def test_more_does_not_take_a_folder_another_session_is_starting(self):
        self.claim("--more")  # AV-1 claimed, no state yet: a live start
        self.assertIn("EXISTS", self.run_script("tempo_state.py", "claim", self.root, "--id", "AV-1", "--more", code=3))
        self.assertFalse((self.root / "AV-1-2").exists())

    def test_a_follow_up_is_listed_on_the_ledger(self):
        self.assertIn("LEDGER: NIL", self.claim("--more"))
        self.finish("AV-1")
        self.tk("init", "--title", "T")
        self.tk("link", "--task", "AV-1")
        out = self.claim("--more")
        self.assertIn("TASK: AV-1-2", out)
        self.assertIn("ledger.md", out)
        tasks = [t["task"] for t in json.loads(self.tk("show", "--json"))["tasks"]]
        self.assertEqual(tasks, ["AV-1", "AV-1-2"])

    def test_the_tickets_folder_never_takes_a_local_id(self):
        self.tk("init", "--title", "T")
        self.assertIn("TASK: T-001", self.run_script("tempo_state.py", "claim", self.root))


class LedgerTrigger(unittest.TestCase):
    """Orchestrator 1.6.4.1 builds a ledger for any ticket with child cards, not only child stories (#193)."""

    def rule(self):
        text = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if "1.6.4.1 Build it once" in l)
        return line

    def test_the_trigger_is_any_child_card(self):
        rule = self.rule()
        self.assertIn("the ticket has child cards or this is a second task on the key", rule)
        self.assertNotIn("has child stories", rule)

    def test_a_story_with_sub_tasks_gets_one_story_item_per_sub_task(self):
        rule = self.rule()
        self.assertIn("one item per child card (`STORY`, `--card <child key>`)", rule)
        self.assertIn("A Story whose children are Sub-tasks gets a ledger", rule)

    def test_a_child_already_done_starts_done_and_is_never_moved_back(self):
        self.assertIn("one already done or closed `--state DONE`", self.rule())
        text = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        sync = next(l for l in text.splitlines() if "1.10.2.2 Cards." in l)
        self.assertIn("a child that was done before the task started is never moved back", sync)

    def test_a_task_on_a_child_card_uses_its_parents_ledger(self):
        text = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        rule = next(l for l in text.splitlines() if "1.6.4.5 A task on a child card" in l)
        self.assertIn("`<ticket> show .tempo <PARENT>` finds a ledger", rule)
        self.assertIn("`<ticket> cards .tempo <PARENT> --event <event> --card <KEY>`", rule)

    def test_the_parents_ledger_comes_before_the_second_task_trigger(self):
        self.assertIn("this is a second task on the key (1.6.0) whose parent has no ledger (1.6.4.5)", self.rule())
        text = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        rule = next(l for l in text.splitlines() if "1.6.4.5 A task on a child card" in l)
        self.assertIn("this rule comes before 1.6.4.1", rule)
        self.assertIn("IF `<KEY>` has a ledger too", rule)


class SubTaskCards(Base):
    """A Story with Sub-task children moves each Sub-task card once its work ships (#196): a single run (one Sub-task)
    and a split run (three Sub-tasks built as slices S-1 to S-3, written back by the parent at SHIP)."""

    def tk(self, cmd, *args, code=0):
        return self.run_script("tempo_ticket.py", cmd, self.root, "PD-1", *args, code=code)

    def story(self, subs):
        self.tk("init", "--title", "Story", "--tracker", "jira")
        ids = {}
        for s in subs:
            ids[s] = self.tk("add", "--kind", "STORY", "--card", s, "--text", f"sub-task {s}").split()[-1]
            self.tk("add", "--kind", "CRITERION", "--card", s, "--text", f"{s} done-when line")
        return ids

    def ready(self, event, subs):
        out = self.tk("cards", "--event", event, *[x for s in subs for x in ("--card", s)])
        return {l.split()[1] for l in out.splitlines() if l.startswith("READY:")}, out

    def ship(self, subs, pr="https://x.test/pull/9"):
        """1.6.4.3 at the (parent's) SHIP: every item of the cards the PR holds DONE, with the task and the PR."""
        for i in json.loads(self.tk("show", "--json"))["items"]:
            if i["card"] in subs:
                self.tk("set", i["id"], "--state", "DONE", "--task", "PD-1", "--pr", pr)

    def test_a_single_run_moves_its_one_sub_task_and_the_story(self):
        self.story(["PD-2"])
        before, out = self.ready("pr", ["PD-2"])
        self.assertEqual(before, set())
        self.assertIn("HOLD: PD-2 2 item(s) not done", out)
        self.ship(["PD-2"])
        ready, _ = self.ready("pr", ["PD-2"])
        self.assertEqual(ready, {"PD-1", "PD-2"})
        for c in ready:
            self.tk("moved", "--card", c, "--event", "pr")
        self.assertEqual(self.ready("pr", ["PD-2"])[0], set())
        self.assertEqual(self.ready("merged", ["PD-2"])[0], {"PD-1", "PD-2"})

    def test_a_split_parent_moves_every_sub_task_card_its_slices_built(self):
        subs = ["PD-2", "PD-3", "PD-4"]
        self.story(subs)
        # The slices never touch the ledger (9.4.2): with S-1 to S-3 DONE and no SHIP yet, every card holds.
        self.assertEqual(self.ready("pr", subs)[0], set())
        self.ship(subs)
        ready, out = self.ready("pr", subs)
        self.assertEqual(ready, {"PD-1", *subs}, out)
        for c in sorted(ready):
            self.assertIn(f"MOVED: {c} pr", self.tk("moved", "--card", c, "--event", "pr"))
        _, out = self.ready("pr", subs)
        self.assertEqual(out.count("MOVED:"), 4, out)
        self.assertEqual(self.ready("merged", subs)[0], {"PD-1", *subs})

    def test_a_sub_task_the_pr_only_partly_holds_keeps_its_card_and_the_story(self):
        subs = ["PD-2", "PD-3", "PD-4"]
        self.story(subs)
        self.ship(["PD-2", "PD-3"])
        crit = next(i["id"] for i in json.loads(self.tk("show", "--json"))["items"]
                    if i["card"] == "PD-4" and i["kind"] == "CRITERION")
        self.tk("set", crit, "--state", "PARTLY")
        ready, out = self.ready("pr", subs)
        self.assertEqual(ready, {"PD-2", "PD-3"})
        self.assertIn("HOLD: PD-4", out)
        self.assertIn("HOLD: PD-1", out)


class SubTaskCardsRule(unittest.TestCase):
    """The orchestrator text that drives the moves above (#196)."""

    def line(self, start):
        text = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        return next(l for l in text.splitlines() if start in l)

    def test_a_split_parent_sets_each_sub_task_item_from_its_slices_at_ship(self):
        rule = self.line("9.4.2 Ledger.")
        self.assertIn("slices do not touch it", rule)
        self.assertIn("each slice names the ledger items", rule)
        self.assertIn("1.10.2.2", rule)

    def test_a_card_move_is_recorded_only_when_the_tracker_moved_it(self):
        rule = self.line("1.10.2.2 Cards.")
        self.assertIn("`SYNC: OFF`", rule)
        self.assertIn("record nothing", rule)


if __name__ == "__main__":
    unittest.main()
