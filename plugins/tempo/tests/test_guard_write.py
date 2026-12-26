"""Tests for hooks/guard_write.py: which role may write where, and that it acts only in a TEMPO session.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders, with TEMPO_CACHE pointed at one.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # state_seed.py
import state_seed  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import register  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
HOOK = PLUGIN / "hooks" / "guard_write.py"
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
spec = importlib.util.spec_from_file_location("guard_write", HOOK)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class Denied(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.repo, True)

    def no(self, agent, rel):
        return guard.denied(agent, str(self.repo / rel))

    def test_each_role_writes_only_its_own_documents(self):
        ok = [("tempo:reviewer", ".tempo/T-001/review/correctness-r1.md"), ("tempo:reviewer", ".tempo/T-001/review/spec-precheck.md"),
              ("tempo:verifier", ".tempo/T-001/findings-r2.md"), ("tempo:verifier", ".tempo/AV-1-s2/findings-ci-1.md"),
              ("tempo:qa", ".tempo/T-001/qa-r1.md"), ("tempo:qa", ".tempo/T-001/qa/AC-1.png"), ("tempo:qa", ".tempo/W-3/qa-joint-r1.md"),
              # builders, the main session and other plugins' agents are not this guard's business
              ("tempo:builder", "src/app.py"), ("tempo:architect", ".tempo/T-001/spec.md"), (None, "src/app.py"),
              ("", "src/app.py"), ("reviewer", "src/app.py"), ("other:reviewer", "src/app.py")]
        for agent, rel in ok:
            self.assertIsNone(self.no(agent, rel), (agent, rel))
        bad = [("tempo:reviewer", "src/app.py"), ("tempo:reviewer", ".tempo/T-001/findings-r1.md"), ("tempo:reviewer", ".tempo/rules.md"),
               ("tempo:reviewer", ".tempo/T-001/review/../../../src/app.py"), ("tempo:verifier", ".tempo/T-001/review/x.md"),
               ("tempo:verifier", "tests/test_x.py"), ("tempo:qa", "src/app.py"), ("tempo:qa", ".tempo/T-001/spec.md"),
               ("tempo:scout", ".tempo/T-001/context.md"), ("tempo:reviewer", "review/x.md")]
        for agent, rel in bad:
            self.assertEqual(self.no(agent, rel), agent.split(":")[1], (agent, rel))

    def test_the_investigator_writes_only_its_two_documents(self):
        """/tempo:investigate is read-only (orchestrator 13): the investigator answers, it never fixes."""
        for rel in (".tempo/INV-AV-1/investigation.md", ".tempo/T-002/hypotheses.md"):
            self.assertIsNone(self.no("tempo:investigator", rel), rel)
        for rel in ("src/app.py", ".tempo/INV-AV-1/spec.md", ".tempo/INV-AV-1/explore/x.md", "investigation.md",
                    ".tempo/T-002/qa/hypotheses.md"):
            self.assertEqual(self.no("tempo:investigator", rel), "investigator", rel)

    def test_a_scout_writes_only_its_reply(self):
        self.assertIsNone(self.no("tempo:scout", ".tempo/T-001/explore/CODE-PATHS.md"))
        for rel in ("src/app.py", ".tempo/T-001/task.md", "explore/CODE-PATHS.md", ".tempo/T-001/explore/../spec.md"):
            self.assertEqual(self.no("tempo:scout", rel), "scout", rel)

    def test_relative_path_reads_from_cwd(self):
        self.assertIsNone(guard.denied("tempo:qa", ".tempo/T-001/qa-r1.md", str(self.repo)))
        self.assertEqual(guard.denied("tempo:qa", "lib/a.dart", str(self.repo)), "qa")

    @unittest.skipIf(sys.platform == "win32", "symlinks need privileges on Windows")
    def test_a_link_out_of_the_review_folder_is_read_through(self):
        (self.repo / ".tempo" / "T-001" / "review").mkdir(parents=True)
        (self.repo / "src").mkdir()
        os.symlink(self.repo / "src", self.repo / ".tempo" / "T-001" / "review" / "out")
        self.assertEqual(self.no("tempo:reviewer", ".tempo/T-001/review/out/app.py"), "reviewer")


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-write-test-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "4242"}

    def hook(self, agent, path):
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(path), "content": "x"}, "cwd": str(self.tmp)}
        if agent:
            payload["agent_type"] = agent
        r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_denies_only_in_a_running_tempo_session(self):
        src = self.tmp / "repo" / "src" / "app.py"
        self.assertEqual(self.hook("tempo:reviewer", src), "")  # no TEMPO session: the hook does nothing
        task = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], self.env)
        out = json.loads(self.hook("tempo:reviewer", src))["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn(".tempo/<task-id>/review/*", out["permissionDecisionReason"])
        self.assertIn(".tempo/<task-id>/explore/*", json.loads(self.hook("tempo:scout", task / "context.md"))["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(self.hook("tempo:reviewer", task / "review" / "security-r1.md"), "")
        self.assertEqual(self.hook("tempo:builder", src), "")
        self.assertEqual(self.hook(None, src), "")  # the main session
        state_seed.seed_task(task.parent, task.name, {"status": "DONE"})
        self.assertEqual(self.hook("tempo:reviewer", src), "")  # the session's task ended

    def test_a_store_that_cannot_be_read_allows_the_write_and_says_so(self):
        src = self.tmp / "repo" / "src" / "app.py"
        task = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], self.env)
        (self.tmp / "cache" / "tempo.db").write_bytes(b"not a database\n" * 300)
        out = json.loads(self.hook("tempo:reviewer", src))
        self.assertEqual(set(out), {"systemMessage"})
        self.assertIn("guard is off", out["systemMessage"])
        self.assertIn("damaged", out["systemMessage"])
        self.assertEqual(self.hook("tempo:builder", src), "")  # a role with no rule needs no store

    def test_dropped_task_not_live(self):
        src = self.tmp / "repo" / "src" / "app.py"
        task = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], self.env)
        self.assertTrue(self.hook("tempo:reviewer", src))  # running: denied
        state_seed.seed_task(task.parent, task.name, {"status": "DROPPED", "dropped": {"why": "x"}})
        self.assertEqual(self.hook("tempo:reviewer", src), "")  # dropped: not live


if __name__ == "__main__":
    unittest.main()
