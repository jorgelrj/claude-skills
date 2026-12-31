"""Tests for tempo_prompt.py: a prompt file from the task's shared facts, refused when something an agent needs is missing."""
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_prompt  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _agents  # noqa: E402
import state_seed  # noqa: E402

CFG = '''import json, sys
if sys.argv[1] == "cmd":
    v = {"test_one": "export A=1; npm test -- {pattern}", "lint": "npm run lint"}.get(sys.argv[2])
    print(v) if v else sys.exit(f"NIL: command '{sys.argv[2]}' is not set")
else:
    print(json.dumps({"live": True, "surfaces": [], "limitations": [{"name": "pay sandbox", "why": "x"}]}))
'''


class Task(unittest.TestCase):
    """A seeded task folder and the calls on it."""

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


class Prompt(Task):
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
            text = _agents.text(role)
            for mode in tempo_prompt.MODES.get(role, []):
                self.assertRegex(text, rf"\b{re.escape(mode)}\b", role)


class ModeFiles(Task):
    """A prompt names the Mode files of its role and mode, and no other (the reviewer: of its lens)."""

    def files(self, role, mode=None, lens=None, again=False, label="a"):
        args = ["--role", role, "--label", label, "--output", "out.md", *(["--mode", mode] if mode else []),
                *(["--field", f"lens={lens}"] if lens else []), *(["--again"] if again else [])]
        for name in sorted({f for k, v in tempo_prompt.REQUIRED.items() if k[0] == role for f in v} - {"lens"}):
            args += ["--field", f"{name}=x"]
        out = self.run_it("make", *args)
        path = Path(re.search(r"^PROMPT: (.*)$", out, re.M)[1])
        found = [Path(x) for x in re.findall(r"^- Mode file: (.*)$", path.read_text(), re.M)]
        for p in found:
            self.assertEqual((p.parent, p.is_file()), (PLUGIN / "modes", True), p)
        return [p.stem for p in found]

    CASES = [
        ("architect", "SPEC", None, ["architect-spec"]),
        ("architect", "HANDOFF", None, ["architect-handoff"]),
        ("architect", "SPEC+HANDOFF", None, ["architect-spec", "architect-handoff", "architect-spec-handoff"]),
        ("architect", "PLAN", None, ["architect-plan"]),
        ("architect", "AMEND", None, ["architect-amend"]),
        ("builder", "PREFLIGHT", None, ["builder-preflight"]),
        ("builder", "BUILD", None, ["builder-build"]),
        ("builder", "FIX", None, ["builder-fix"]),
        ("integrator", "MERGE", None, ["integrator-merge"]),
        ("integrator", "REBASE", None, ["integrator-rebase"]),
        ("integrator", "UPDATE", None, ["integrator-update"]),
        ("integrator", "START", None, ["integrator-start"]),
        ("reproducer", "BUG", None, ["reproducer-bug", "reproducer-reproduce", "reproducer-root-cause"]),
        ("reproducer", "REPRODUCE", None, ["reproducer-reproduce"]),
        ("reproducer", "ROOT-CAUSE", None, ["reproducer-root-cause"]),
        ("investigator", "HYPOTHESES", None, ["investigator-hypotheses"]),
        ("investigator", "QUESTIONS", None, ["investigator-questions"]),
        ("qa", None, None, []),
        ("qa", "JOINT", None, ["qa-joint"]),
        ("qa", "STANDALONE", None, ["qa-standalone"]),
        ("reviewer", None, "CORRECTNESS", ["reviewer-diff"]),
        ("reviewer", None, "SECURITY", ["reviewer-diff"]),
        ("reviewer", None, "SPEC", ["reviewer-diff"]),
        ("reviewer", None, "ORDER", ["reviewer-diff"]),
        ("reviewer", None, "SPEC-PRECHECK", ["reviewer-spec-precheck"]),
        ("reviewer", None, "HIGH-CHECK", ["reviewer-high-check"]),
        ("reviewer", None, "REPRO-CHANGE", ["reviewer-repro-change"]),
        ("reviewer", None, "DOCS-DELIVERY", ["reviewer-docs-delivery"]),
        ("scout", None, "CODE", []),
        ("triage", None, None, []),
    ]

    def test_a_first_prompt_and_a_continuation_name_the_mode_files(self):
        self.common()
        for n, (role, mode, lens, want) in enumerate(self.CASES):
            with self.subTest(role=role, mode=mode, lens=lens):
                self.assertEqual(self.files(role, mode, lens, label=f"a{n}"), want)
                self.assertEqual(self.files(role, mode, lens, again=True, label=f"a{n}"), want)

    def test_a_continuation_with_no_lens_keeps_the_one_of_the_first_prompt(self):
        self.common()
        self.files("reviewer", lens="SPEC")
        self.assertEqual(self.files("reviewer", again=True), ["reviewer-diff"])

    def test_the_mode_file_lines_follow_the_mode_line(self):
        self.common()
        self.files("architect", "SPEC+HANDOFF")
        lines = (self.d / "prompts" / "a.md").read_text().splitlines()
        at = lines.index("- Mode: SPEC+HANDOFF")
        self.assertEqual([x.split(":")[0] for x in lines[at + 1:at + 4]], ["- Mode file"] * 3)

    def test_qa_refuses_a_mode_it_does_not_have(self):
        self.common()
        self.assertIn("qa has no mode SOLO", self.run_it("make", "--role", "qa", "--mode", "SOLO", "--label", "a",
                                                          "--output", "out.md", code=2))

    def prompts(self):
        return {p.name: p.read_text() for p in (self.d / "prompts").iterdir()}

    def test_a_reviewer_lens_with_no_entry_is_refused_and_nothing_is_written(self):
        self.common()
        self.files("reviewer", lens="SPEC")
        before = self.prompts()
        names = [lens for role, lens in tempo_prompt.MODE_FILES if role == "reviewer"]
        for lens in ("spec", "NOPE"):
            for label, again in (("b", []), ("a", ["--again"])):
                with self.subTest(lens=lens, again=bool(again)):
                    out = self.run_it("make", "--role", "reviewer", "--label", label, "--output", "out.md",
                                      "--field", f"lens={lens}", *again, code=2)
                    self.assertIn(f"reviewer has no lens {lens}: {', '.join(names)}", out)
                    self.assertEqual(self.prompts(), before)

    def test_a_first_prompt_with_no_lens_line_goes_on_with_no_mode_file(self):
        self.common()
        (self.d / "prompts" / "a.md").write_text("# a\n")  # an older TEMPO wrote it
        self.assertEqual(self.files("reviewer", again=True), [])

    def test_the_lens_of_another_role_is_not_checked(self):
        self.common()
        self.assertEqual(self.files("scout", lens="NOPE"), [])

    def test_a_named_file_that_is_not_there_writes_nothing(self):
        self.common()
        argv = ["make", str(self.d), "--role", "architect", "--mode", "AMEND", "--label", "a", "--output", "out.md"]
        with mock.patch.dict(tempo_prompt.MODE_FILES, {("architect", "AMEND"): ["architect-gone"]}), \
                contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as end:
            tempo_prompt.main(argv)
        self.assertEqual(end.exception.code, 2)
        self.assertIn("architect-gone.md", err.getvalue())
        self.assertEqual([p.name for p in (self.d / "prompts").iterdir()], ["common.json"])


if __name__ == "__main__":
    unittest.main()
