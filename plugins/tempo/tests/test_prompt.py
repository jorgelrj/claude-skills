"""Tests for tempo_prompt.py: a prompt file from the task's shared facts, refused when something an agent needs is missing."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_prompt  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

CFG = '''import json, sys
if sys.argv[1] == "cmd":
    v = {"test_one": "export A=1; npm test -- {pattern}", "lint": "npm run lint"}.get(sys.argv[2])
    print(v) if v else sys.exit(f"NIL: command '{sys.argv[2]}' is not set")
else:
    print(json.dumps({"live": True, "surfaces": [], "limitations": [{"name": "pay sandbox", "why": "x"}]}))
'''


class Prompt(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.d = self.root / ".tempo" / "T-001"
        self.d.mkdir(parents=True)
        state_seed.seed_task(self.d.parent, self.d.name, {})
        (self.d / "wo-01.md").write_text("x")

    def run_it(self, cmd, *args, code=0):
        r = subprocess.run([sys.executable, tempo_prompt.__file__, cmd, str(self.d), *args], capture_output=True, text=True)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def common(self):
        (self.root / "cfg.py").write_text(CFG)
        facts = {f for role in tempo_prompt.ROLES.values() for f in role[0]} - set(tempo_prompt.COMMANDS) - {"qa"}
        sets = [x for f in sorted(facts | {"language"}) for x in ("--set", f"{f}=the {f}")]
        return self.run_it("common", "--cfg", f"{sys.executable} {self.root / 'cfg.py'}", "--repo", str(self.root), *sets)

    BUILD = ["--role", "builder", "--mode", "BUILD", "--label", "builder-WO-01", "--output", "report-01.md"]

    def test_a_builder_prompt_carries_its_facts_fields_and_paths(self):
        self.assertNotIn("NOT SET", self.common())
        out = self.run_it("make", *self.BUILD, "--input", str(self.d / "wo-01.md"), "--field", "worktree=/w", "--field", "branch=b=1")
        text = (self.d / "prompts" / "builder-WO-01.md").read_text()
        for want in ("- Mode: BUILD", "- worktree: /w", "- branch: b=1", f"  - {self.d}/wo-01.md", f"- Output: {self.d}/report-01.md",
                     "- test_one: export A=1; npm test -- {pattern}", "- typecheck: NIL", "work-report.md", "--limit 'pay sandbox'",
                     f"tempo_run.py --task {self.d}", "- Saved rules: NIL", "Write the prose in the language"):
            self.assertIn(want, text)
        rec = json.loads((self.d / "prompts" / "builder-WO-01.json").read_text())
        self.assertEqual(rec, {"label": "builder-WO-01", "output": f"{self.d}/report-01.md", "prompt": f"{self.d}/prompts/builder-WO-01.md"})
        self.assertIn(f"SEND: Read {rec['prompt']} first", out)

    def test_what_is_missing_is_refused_and_nothing_is_written(self):
        self.assertIn("shared facts not set", self.run_it("make", *self.BUILD, "--field", "worktree=/w", "--field", "branch=b", code=2))
        self.common()
        self.assertIn("needs --field branch", self.run_it("make", *self.BUILD, "--field", "worktree=/w", code=2))
        self.assertIn("no such input", self.run_it("make", *self.BUILD, "--field", "worktree=/w", "--field", "branch=b", "--input", "/nope", code=2))
        bad = [*self.BUILD[:-1], "../../x.md", "--field", "worktree=/w", "--field", "branch=b"]
        self.assertIn("outside the task folder", self.run_it("make", *bad, code=2))
        self.assertEqual([p.name for p in (self.d / "prompts").iterdir()], ["common.json"])

    def test_a_continuation_holds_only_what_changed(self):
        self.common()
        self.run_it("make", "--again", *self.BUILD[:2], "--mode", "FIX", *self.BUILD[4:], "--field", "findings=F-1")
        text = (self.d / "prompts" / "builder-WO-01-fix.md").read_text()
        self.assertIn("- findings: F-1", text)
        self.assertNotIn("test_one", text)

    def test_common_keeps_what_it_is_not_given_and_refuses_an_unknown_fact(self):
        self.common()
        self.run_it("common", "--set", "docs line=NEW")
        facts = json.loads((self.d / "prompts" / "common.json").read_text())
        self.assertEqual((facts["docs line"], facts["lint"], facts["limits"]), ("NEW", "npm run lint", ["pay sandbox"]))
        self.assertIn("unknown fact", self.run_it("common", "--set", "docsline=x", code=2))

    def test_every_role_and_mode_is_one_the_agent_files_have(self):
        for role in tempo_prompt.ROLES:
            text = (PLUGIN / "agents" / f"{role}.md").read_text()
            for mode in tempo_prompt.MODES.get(role, []):
                self.assertRegex(text, rf"\b{re.escape(mode)}\b", role)


if __name__ == "__main__":
    unittest.main()
