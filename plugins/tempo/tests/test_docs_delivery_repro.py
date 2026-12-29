"""A docs delivery (`tempo_docs.py ack`, committed as `docs: confirm docs current`) in a tracked docs home must not
make its pull request conflict with the base, and the review audit must find its reviewers under CLAUDE_CONFIG_DIR.

Run: python3 -m unittest discover -s <plugin>/tests -p test_docs_delivery_repro.py -v
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / "skills"
DOCS = SKILLS / "docs" / "scripts" / "tempo_docs.py"
STATE = SKILLS / "orchestrator" / "scripts" / "tempo_state.py"


class DocsDelivery(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-docs-delivery-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)

    def git(self, *args, check=True):
        r = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                           capture_output=True, text=True, encoding="utf-8")
        if check:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.strip()

    def write(self, path, text):
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def docs(self, *args):
        r = subprocess.run([sys.executable, str(DOCS), *args, "--repo", str(self.repo)], capture_output=True,
                           text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.splitlines()

    def deliver(self, branch, path):
        """A pull request that changes one file, finds the doc stale, and confirms it current."""
        self.git("checkout", "-q", "-b", branch, "main")
        self.write(path, f"{branch}\n")
        self.commit(f"feat: {branch}")
        self.assertRegex(self.docs("status")[-1], r"^DOCS: STALE \d+$")  # a doc whose code moved still fails the check
        self.docs("ack", "--doc", "docs/architecture.md")
        self.commit("docs: confirm docs current")
        self.assertEqual(self.docs("status")[-1], "DOCS: OK")

    def test_a_second_docs_delivery_rebases_onto_the_first_without_a_conflict(self):
        for name in "abcdefghij":
            self.write(f"src/{name}.py", "0\n")
        self.write("docs/index.md", "# Docs\n- [Architecture](architecture.md)\n")
        self.write("docs/architecture.md", "The code lives in `src/`.\n")
        self.commit("base")
        for n in range(1, 13):  # src/ is a folder most changes touch
            self.write("src/e.py", f"{n}\n")
            self.commit(f"feat: change {n}")
        self.docs("stamp")
        self.commit("docs: refresh")
        self.assertEqual(self.docs("status")[-1], "DOCS: OK")

        self.deliver("one", "src/a.py")
        self.deliver("two", "src/j.py")  # no file in common with the first pull request
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--squash", "one")
        self.commit("feat: one (squashed)")

        self.git("checkout", "-q", "two")
        self.git("rebase", "main", check=False)
        conflicts = self.git("diff", "--name-only", "--diff-filter=U").splitlines()
        self.assertEqual(conflicts, [], "the docs delivery made its pull request conflict with the base")

    def test_the_review_audit_finds_its_reviewers_under_claude_config_dir(self):
        self.write("app.py", "1\n")
        base = self.commit("base")
        self.write("app.py", "2\n")
        head = self.commit("change")
        meta = {}
        for folder in (self.tmp / "home" / ".claude", self.tmp / "claude"):
            meta[folder.name] = folder / "projects" / "p" / "s" / "subagents"
            meta[folder.name].mkdir(parents=True)
        (meta[".claude"] / "agent-other.meta.json").write_text("{}")  # the default folder holds other sessions
        env = {**os.environ, "HOME": str(self.tmp / "home"), "USERPROFILE": str(self.tmp / "home"),
               "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"), "TEMPO_CACHE": str(self.tmp / "cache"),
               "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_OWNER": "0", "TEMPO_NOTIFY": "0"}
        env.pop("TEMPO_SUBAGENTS", None)
        task = self.repo / ".tempo" / "T-001"

        def state(cmd, *args, codes=(0,)):
            r = subprocess.run([sys.executable, str(STATE), cmd, str(task), *args], capture_output=True, text=True,
                               encoding="utf-8", env=env)
            self.assertIn(r.returncode, codes, r.stdout + r.stderr)
            return r.stdout + r.stderr

        state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "Title", "--base-branch", "main",
              "--base-commit", base)
        state("set", "--lane", "M")
        (task / "review").mkdir()
        for lens in ("correctness", "spec"):
            state("agent", "start", f"a{lens}", "--label", f"reviewer-{lens}-r1",
                  "--output", f".tempo/T-001/review/{lens}-r1.md")
            (task / "review" / f"{lens}-r1.md").write_text(f"# Raw Findings: T-001 / {lens.upper()} / r1\n")
            (meta["claude"] / f"agent-a{lens}.meta.json").write_text("{}")
        (task / "findings-r1.md").write_text(
            "# Findings: T-001 / R1\nInputs: review files · Issued by: tempo_findings.py\n\n"
            "## 1 Scope\n- Round: 1 of 3. Kind: FULL\n- Lenses: CORRECTNESS, SPEC\n"
            f"- Diff: {base[:9]}..{head[:9]}\n- Fix diff: NIL\n\n"
            "## 2 Confirmed findings\n- NIL\n\n## 3 Dropped findings\n- NIL\n\n## 4 Sibling sweep\n- NIL\n\n"
            "## 5 Left open\n- NIL\n\n## 6 Result\n- PASS\n- Introduced findings: 0. Areas: NIL\n", encoding="utf-8")
        out = state("reviews", "--head", head, codes=(0, 1))
        self.assertEqual(out.strip().splitlines()[-1], "REVIEWS: OK", out)
