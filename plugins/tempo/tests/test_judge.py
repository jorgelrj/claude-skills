"""Tests for `tempo_state.py judge`, which records a judgement the engine asked for.

Run: python3 plugins/tempo/tests/run_tests.py test_judge
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
STATE = SCRIPTS / "tempo_state.py"
sys.path.insert(0, str(SCRIPTS))
import state_seed  # noqa: E402
import tempo_say  # noqa: E402
import tempo_state  # noqa: E402

JUDGES = {
    "search": ("found", "thin"), "external": ("yes", "no"), "local-ids": ("clean", "reworded"),
    "plan": ("ok", "raise", "keep", "return"), "scope": ("pass", "fix", "amend"),
    "deviation": ("none", "amended", "fixed"), "drift": ("none", "rebased", "skipped"),
    "integrate": ("script", "agent"), "lane-limits": ("s", "m"), "repro-guard": ("pass", "fail")}


class Judge(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp / "cache")
        self.d = self.task()

    def task(self, tid="T-001", **extra):
        state = tempo_state.new_state(tid, "FEATURE", "a change", "main", "abc1234")
        return state_seed.seed_task(self.tmp / "repo" / ".tempo", tid, {**state, **extra})

    def judge(self, *args, d=None):
        return subprocess.run([sys.executable, str(STATE), "judge", str(d or self.d), *args], capture_output=True,
                              text=True, encoding="utf-8")

    def show(self):
        r = subprocess.run([sys.executable, str(STATE), "show", str(self.d), "--json"], capture_output=True, text=True)
        return json.loads(r.stdout)

    def stored(self):
        return tempo_state.read_stored(self.d), tempo_state.stored_events(self.d)

    def test_the_choices_are_the_contract(self):
        self.assertEqual(tempo_say.JUDGES, JUDGES)

    def test_it_stores_the_judgement_and_one_event(self):
        r = self.judge("external", "no", "--why", "no service")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.show()["judgements"]["external"]
        self.assertEqual((got["choice"], got["why"]), ("no", "no service"))
        self.assertTrue(got["at"])
        events = [e for e in tempo_state.stored_events(self.d) if e["ev"] == "judge"]
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["code"], events[0]["choice"], events[0]["why"], events[0]["state"]),
                         ("external", "no", "no service", "TRIAGE/RUNNING"))

    def test_a_code_with_a_subject_and_the_newest_choice_stands(self):
        for choice in ("fix", "pass"):
            r = self.judge("scope:WO-01@abc1234", choice, "--why", "looked")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.show()["judgements"]["scope:WO-01@abc1234"]["choice"], "pass")
        self.assertEqual(len([e for e in tempo_state.stored_events(self.d) if e["ev"] == "judge"]), 2)

    def test_a_refusal_names_the_choices_and_writes_nothing(self):
        self.assertEqual(self.judge("external", "no", "--why", "no service").returncode, 0)
        before = self.stored()
        for args, words in ((("external", "maybe", "--why", "x"), "yes, no"),
                            (("nothing", "yes", "--why", "x"), "external"),
                            (("external:", "no", "--why", "x"), "yes, no"),
                            (("external:a/b", "no", "--why", "x"), "yes, no"),
                            (("external", "yes", "--why", "  "), "yes, no"),
                            (("external", "yes"), "yes, no")):
            with self.subTest(args=args):
                r = self.judge(*args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(words, r.stderr)
                self.assertEqual(self.stored(), before)
        self.assertEqual(self.show()["judgements"]["external"]["choice"], "no")

    def test_an_ended_task_is_refused(self):
        for status in ("DONE", "FAILED", "ABORTED", "DROPPED"):
            with self.subTest(status):
                d = self.task(f"T-{status}", status=status)
                r = self.judge("external", "no", "--why", "x", d=d)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("yes, no", r.stderr)
                self.assertNotIn("judgements", tempo_state.read_stored(d))
                self.assertEqual(tempo_state.stored_events(d), [])


class SetFlow(Judge):
    """`set --flow` corrects the flow that `init` guessed, only while the task is at TRIAGE."""

    def set(self, *args, d=None):
        return subprocess.run([sys.executable, str(STATE), "set", str(d or self.d), *args], capture_output=True,
                              text=True, encoding="utf-8")

    def test_it_changes_the_flow_and_the_branch_at_triage(self):
        for flow in ("BUG", "FEATURE"):
            r = self.set("--flow", flow, "--task-branch", "fix/x")
            self.assertEqual(r.returncode, 0, r.stderr)
            stored, events = self.stored()
            self.assertEqual((stored["flow"], stored["task_branch"], events[-1]["flow"]), (flow, "fix/x", flow))

    def test_it_is_refused_past_triage_and_for_the_other_flows_with_nothing_written(self):
        cases = [("T-002", {"stage": "EXPLORE"}), ("T-003", {"flow": "QA", "stage": "QA"}), ("T-004", {"flow": "INV"}),
                 ("T-005", {"flow": "WORKSPACE"})]
        for tid, extra in cases:
            with self.subTest(extra):
                d = self.task(tid, **extra)
                before = tempo_state.read_stored(d), tempo_state.stored_events(d)
                r = self.set("--flow", "BUG", d=d)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual((tempo_state.read_stored(d), tempo_state.stored_events(d)), before)


class StoredEvents(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp / "cache")

    def test_the_events_of_the_task_in_order_and_none_for_no_task(self):
        state = tempo_state.new_state("T-001", "FEATURE", "a change", "main", "abc1234")
        d = state_seed.seed_task(self.tmp / "repo" / ".tempo", "T-001", state,
                                 events=[{"ev": "init"}, {"ev": "set"}])
        self.assertEqual([e["ev"] for e in tempo_state.stored_events(d)], ["init", "set"])
        self.assertEqual(tempo_state.stored_events(d.parent / "T-009"), [])


if __name__ == "__main__":
    unittest.main()
