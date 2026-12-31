"""Tests for hooks/reorient.py, the SessionStart `compact` hook, and for how it sits beside check_update.py.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
HOOK = PLUGIN / "hooks" / "reorient.py"
UPDATE = PLUGIN / "hooks" / "check_update.py"
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import state_seed  # noqa: E402
import tempo_procs  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import owners, register  # noqa: E402


class Reorient(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        (self.repo / "src").mkdir(parents=True)
        self.cache = self.tmp / "cache"  # an empty session registry: the hook falls back to the checkout
        state_seed.use(self, self.cache)

    def task(self, tid, stage, status="RUNNING", root=None, **extra):
        d = (root or self.repo) / ".tempo" / tid
        state_seed.seed_task(d.parent, d.name, {"task": tid, "stage": stage, "status": status, "mode": "FULL",
                                                  "next": None, "waiting": None, **extra})
        return d

    def run_hook(self, cwd=None, source="compact", cache=None):
        env = {**os.environ, "TEMPO_CACHE": str(cache or self.cache)}
        payload = json.dumps({"hook_event_name": "SessionStart", "source": source, "cwd": str(cwd or self.repo)})
        r = subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def context(self, out):
        data = json.loads(out)
        self.assertLessEqual(set(data), {"hookSpecificOutput", "systemMessage"})
        self.assertEqual(data["hookSpecificOutput"]["hookEventName"], "SessionStart")
        return data["hookSpecificOutput"]["additionalContext"]

    def test_a_folder_that_cannot_be_read_is_left_out_beside_a_good_one(self):
        bad = self.task("T-001", "BUILD")
        self.task("T-002", "QA")
        state_seed.break_state(bad)
        text = self.context(self.run_hook())
        self.assertNotIn("T-001", text)
        self.assertIn("- T-002 (", text)

    def test_a_store_that_cannot_be_read_adds_no_note(self):
        self.task("T-001", "BUILD")
        (self.cache / "tempo.db").write_bytes(b"not a database\n" * 300)
        self.assertEqual(self.run_hook(), "")

    def test_no_task_is_silent(self):
        self.assertEqual(self.run_hook(), "")
        (self.repo / ".tempo").mkdir()
        self.assertEqual(self.run_hook(), "")

    def test_running_task_at_review_names_its_section(self):
        d = self.task("T-001", "REVIEW", next="REVIEW round 2")
        text = self.context(self.run_hook())
        self.assertIn("- T-001 (", text)
        self.assertIn("stage REVIEW", text)
        line = next(x for x in text.splitlines() if x.startswith("- T-001 ("))
        self.assertNotIn("§", line)  # the engine has a rule for the stage: no section is left to read
        self.assertIn("tempo_next.py", line)
        self.assertIn("skills/orchestrator/references/after-stage.md", line)
        self.assertIn(f"tempo_state.py show {d.as_posix()}", text)
        self.assertNotIn("state.md", text)
        self.assertIn("Next action: REVIEW round 2", text)
        self.assertIn("skills/orchestrator/SKILL.md", text)

    def test_the_note_names_the_command_of_the_next_action(self):
        d = self.task("T-001", "REVIEW", next="REVIEW round 2")
        text = self.context(self.run_hook())
        script = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_next.py"
        self.assertIn(f"Then run `python3 {script.as_posix()} {d.as_posix()}` and do the one action it prints.", text)
        self.assertLess(text.index("Agents in flight keep running: a compaction is not a restart, so send them no "
                                   "message for it."), text.index("- T-001 ("))

    def test_a_claimed_folder_of_this_session_is_named(self):
        """A claimed folder that only lies in the checkout gets no line; one that this session registered gets one."""
        lies = state_seed.seed_claim(self.repo / ".tempo", "T-002", 424242)
        self.assertEqual(self.run_hook(), "")
        mine = state_seed.seed_claim(self.tmp / "other" / ".tempo", "T-009", 424242)
        env = mock.patch.dict(os.environ, {"TEMPO_OWNER": os.environ.get("TEMPO_OWNER") or "424242"})
        env.start()
        self.addCleanup(env.stop)
        self.assertTrue(owners(os.environ))
        register(self.cache, [mine], dict(os.environ))
        text = self.context(self.run_hook())
        script = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_next.py"
        self.assertIn(f"- T-009 ({mine.as_posix()}): claimed, with no state yet. Run `python3 {script.as_posix()} "
                      f"{mine.as_posix()}`: it prints the `init` that is owed. The request is in this conversation.", text)
        self.assertNotIn(lies.as_posix(), text)

    def test_report_only_flows_name_their_own_sections(self):
        """A /tempo:qa task sits at stage QA and a /tempo:investigate task at INVESTIGATE, but they run under
        orchestrator 12 and 13, not the feature flow's 3.11 and the bug flow's 3.3."""
        self.task("QA-AV-1", "QA", flow="QA")
        self.task("INV-AV-2", "INVESTIGATE", flow="INV")
        self.task("T-003", "QA", flow="FEATURE")
        lines = {l.split(" ")[1]: l for l in self.context(self.run_hook()).splitlines() if l.startswith("- ")}
        self.assertIn("§12 and §4", lines["QA-AV-1"])
        self.assertNotIn("§3.11", lines["QA-AV-1"])
        self.assertIn("§13 and §4", lines["INV-AV-2"])
        self.assertNotIn("§3.3", lines["INV-AV-2"])
        self.assertNotIn("§", lines["T-003"])  # the feature flow's QA is answered by its rule
        self.assertIn("tempo_next.py", lines["T-003"])
        for line in lines.values():
            self.assertIn("references/after-stage.md", line)

    def test_ended_tasks_get_no_note(self):
        self.task("T-001", "DONE", "DONE")
        self.task("T-002", "BUILD", "ABORTED")
        self.task("T-003", "QA", "FAILED")
        self.assertEqual(self.run_hook(), "")

    def test_dropped_task_skipped(self):
        self.task("T-001", "BUILD", "DROPPED", dropped={"why": "x"})
        self.assertEqual(self.run_hook(), "")

    def test_waiting_task_names_its_question(self):
        self.task("T-001", "REVIEW", "WAITING-ON-JORGE", waiting="esc-1.md", autopilot=True)
        text = self.context(self.run_hook())
        self.assertNotIn("§3.10", text)
        self.assertIn("that command says how to ask again", text)
        self.assertIn("waits on Jorge", text)
        self.assertIn("esc-1.md", text)

    def test_a_waiting_task_of_a_stage_that_is_read_is_asked_again_by_the_next_script(self):
        self.task("W-1", "JOINT-QA", "WAITING-ON-JORGE", waiting="esc-1.md")
        text = self.context(self.run_hook())
        line = next(x for x in text.splitlines() if x.startswith("- W-1 "))
        self.assertIn("§6.7 and §4", line)
        self.assertIn("that command says how to ask again", line)
        self.assertNotIn("§4.2", line)

    def test_a_stage_the_next_script_has_a_rule_for_names_no_section(self):
        self.task("T-001", "SPEC", "WAITING-ON-JORGE", waiting="esc-1.md", explain=True, autopilot=True)
        self.task("T-002", "BUILD")
        lines = [x for x in self.context(self.run_hook()).splitlines() if x.startswith("- ")]
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertNotIn("§", line)
            self.assertIn("tempo_next.py", line)
            self.assertIn("references/after-stage.md", line)
        self.assertIn("waits on Jorge", lines[0])
        self.assertIn("esc-1.md", lines[0])

    def test_a_fast_task_is_sent_to_the_fast_lane_file(self):
        self.task("T-001", "BUILD", fast=True)
        self.task("T-002", "BUILD")
        lines = [x for x in self.context(self.run_hook()).splitlines() if x.startswith("- ")]
        self.assertEqual(["fast-lane.md" in x for x in lines], ["T-001" in x for x in lines])

    def test_found_from_a_subfolder_and_a_workspace_above(self):
        self.task("T-001", "CI-WAIT")
        self.task("W-1", "JOINT-QA", root=self.tmp)
        text = self.context(self.run_hook(cwd=self.repo / "src"))
        self.assertNotIn("§3.12", text)
        self.assertIn("§6.7", text)
        self.assertLess(text.index("- T-001 ("), text.index("- W-1 ("))  # nearest first

    def test_what_waits_on_the_person_survives_the_compaction(self):
        self.task("T-001", "SPEC", "WAITING-ON-JORGE", waiting="esc-1.md", wait_seq=1)
        out = json.loads(self.run_hook(cwd=self.tmp))  # from a folder that holds no task: the list is the machine's
        self.assertIn("1 thing waits on you\nWAITS: A-1 repo/T-001", out["systemMessage"])
        self.assertIn("A-1 repo/T-001", out["hookSpecificOutput"]["additionalContext"])

    def test_a_rare_case_names_the_file_that_holds_its_rules(self):
        self.task("QA-AV-1", "QA", flow="QA")
        self.task("T-002", "CI-WAIT", next="CI-WAIT: watch PR 7")
        self.task("T-003", "CI-WAIT", next="CI round 1: collect the evidence")
        self.task("T-004", "BUILD", below=[{"branch": "feat/a", "head": "abc", "url": "u"}])
        self.task("W-1", "REPOS", root=self.tmp)
        lines = {l.split(" ")[1]: l for l in self.context(self.run_hook()).splitlines() if l.startswith("- ")}
        found = {t: re.findall(r"/references/([\w-]+\.md)", l) for t, l in lines.items()}
        self.assertEqual(found, {t: ["after-stage.md", *more] for t, more in {
            "QA-AV-1": ["standalone-qa.md"], "T-002": [], "T-003": ["ci-rounds.md"], "T-004": ["stacked.md"],
            "W-1": ["workspaces.md"]}.items()})

    def test_only_on_compact(self):
        self.task("T-001", "BUILD")
        self.assertEqual(self.run_hook(source="startup"), "")
        self.assertIn("stage BUILD", self.context(self.run_hook(source="compact")))

    def test_session_registry_wins_over_the_checkout(self):
        owner = tempo_procs.find_owner()
        if not owner:
            self.skipTest("no Claude Code process above the test run")
        mine = self.task("T-009", "QA", root=self.tmp / "other")
        self.task("T-001", "BUILD")
        register(self.cache, [mine], dict(os.environ))
        text = self.context(self.run_hook())
        self.assertIn("T-009", text)
        self.assertFalse([l for l in text.splitlines() if l.startswith("- T-001 (")])

    def test_session_registry_check_holds_from_a_tree_whose_path_holds_the_task_id(self):
        """GH-216: the suite runs from a TEMPO worktree such as .tempo/worktrees/T-001-int, and the hook's note names
        the SKILL.md of the tree it runs from, so the output holds that path. test_session_registry_wins_over_the_checkout
        still passes there. The tree is a copy of this plugin under such a path; the owner is this run's Claude Code
        process, or a TEMPO_OWNER mark when there is none, so the test does not skip."""
        self.maxDiff = None
        tree = self.tmp / ".tempo" / "worktrees" / "T-001-int" / "plugins" / "tempo"
        shutil.copytree(PLUGIN, tree, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        owner = tempo_procs.find_owner() or 424242
        result = unittest.TestResult()
        with mock.patch(f"{__name__}.HOOK", tree / "hooks" / "reorient.py"), \
                mock.patch.object(tempo_procs, "find_owner", return_value=owner), \
                mock.patch.dict(os.environ, {"TEMPO_OWNER": str(owner)}):
            Reorient("test_session_registry_wins_over_the_checkout").run(result)
        self.assertEqual(result.skipped, [])
        failures = [tb.strip().splitlines()[-1] for _, tb in result.errors + result.failures]
        self.assertEqual(failures, [], "the registry test fails when the tree's path holds T-001")

    def test_a_broken_state_is_skipped_beside_a_good_one(self):
        self.task("T-002", "BUILD")
        broken = self.repo / ".tempo" / "T-001"
        broken.mkdir(parents=True)
        (broken / "state.json").write_text("[1]")
        text = self.context(self.run_hook())
        self.assertIn("T-002", text)
        self.assertNotIn("T-001", text)

    def test_bad_input_and_broken_state_print_nothing(self):
        d = self.repo / ".tempo" / "T-001"
        d.mkdir(parents=True)
        (d / "state.json").write_text("{not json")
        r = subprocess.run([sys.executable, str(HOOK)], input="garbage", capture_output=True, text=True,
                           cwd=self.repo, env={**os.environ, "TEMPO_CACHE": str(self.cache)})
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_fast(self):
        for n in range(20):
            self.task(f"T-{n:03d}", "BUILD")
        t = time.monotonic()
        self.run_hook()
        self.assertLess(time.monotonic() - t, 2.0)  # well under the 5 s hook timeout, interpreter start included


class BesideCheckUpdate(unittest.TestCase):
    """check_update.py has no matcher, so it fires on compact too: both hooks' outputs reach Claude Code together."""

    def test_hooks_json_keeps_both_entries(self):
        starts = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["SessionStart"]
        plain = [e for e in starts if "matcher" not in e]
        compact = [e for e in starts if e.get("matcher") == "compact"]
        self.assertEqual(len(plain), 1)
        self.assertIn("check_update.py", plain[0]["hooks"][0]["command"])
        self.assertEqual(len(compact), 1)
        self.assertIn("hooks/reorient.py", compact[0]["hooks"][0]["command"])
        self.assertLessEqual(compact[0]["hooks"][0]["timeout"], 10)

    def test_outputs_combine_without_clashing(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        state_seed.use(self, tmp / "cache")
        d = tmp / ".tempo" / "T-001"
        state_seed.seed_task(d.parent, d.name, {"task": "T-001", "stage": "QA", "status": "RUNNING"})
        env = {**os.environ, "TEMPO_CACHE": str(tmp / "cache")}
        payload = json.dumps({"hook_event_name": "SessionStart", "source": "compact", "cwd": str(tmp)})
        ours = subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, env=env).stdout
        # check_update with a newer version published: run its main() with the fetch stubbed, no network
        code = ("import json, sys, runpy, urllib.request, io\n"
                "class R(io.BytesIO):\n"
                "    def __enter__(self): return self\n"
                "    def __exit__(self, *a): return False\n"
                "urllib.request.urlopen = lambda *a, **k: R(json.dumps({'version': '999.0.0'}).encode())\n"
                f"runpy.run_path({str(UPDATE)!r}, run_name='__main__')\n")
        theirs = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout
        a, b = json.loads(ours), json.loads(theirs)  # each prints exactly one JSON object
        self.assertIn("systemMessage", b)
        self.assertFalse(set(a) & set(b), "the two hooks set the same top-level key")
        self.assertNotIn("hookSpecificOutput", b)
        self.assertNotIn("continue", a)
        self.assertNotIn("decision", a)


class HomeFolder(unittest.TestCase):
    def test_a_folder_that_holds_only_the_store_names_no_task(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        home, plain = tmp / "home", tmp / "home" / "plain"
        plain.mkdir(parents=True)
        (home / ".tempo").mkdir()
        (home / ".tempo" / "tempo.db").write_bytes(b"")
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "TEMPO_CACHE": str(tmp / "cache"),
               "TEMPO_NOTIFY": "0"}
        payload = json.dumps({"hook_event_name": "SessionStart", "source": "compact", "cwd": str(plain)})
        r = subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, env=env)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

if __name__ == "__main__":
    unittest.main()
