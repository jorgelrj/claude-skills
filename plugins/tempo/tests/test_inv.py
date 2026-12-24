"""Tests for tempo_inv.py: finding a ticket's investigations, and which of their answers are stale at a later base.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders and a throwaway git repo.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts" / "tempo_inv.py"

DOC = """# Investigation: INV-AV-12
Inputs: AV-12 · Base: main at {base} · Issued by: investigator

## 1 Decision
- Whether the export needs a new endpoint.

## 2 Questions
- Q-1: Does the API export CSV already?
- Q-2: Who may call it?

## 3 Known
- NIL

## 4 Out of scope
- NIL

## 5 Answers
- Q-1: FACT. Yes. Evidence: src/export.py:3
- Q-2: FACT. Admins only. Evidence: ./src/auth.py:9, .github/ci.yml:4 and `rg -n role src`

## 6 Impact
- Scope: NIL
- Lane: S
- Criteria: NIL

## 7 Questions for people
- NIL
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


class Inv(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        (self.repo / "src").mkdir(parents=True)
        git(self.repo.parent, "init", "-q", "-b", "main", str(self.repo))
        git(self.repo, "config", "user.email", "t@example.test")
        git(self.repo, "config", "user.name", "t")
        for name in ("export.py", "auth.py", "other.py"):
            (self.repo / "src" / name).write_text("x = 1\n")
        (self.repo / ".github").mkdir()
        (self.repo / ".github" / "ci.yml").write_text("on: push\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.tempo = self.repo / ".tempo"

    def inv(self, tid, status="DONE", started="2026-12-01 10:00", doc=True, flow="INV"):
        d = self.tempo / tid
        d.mkdir(parents=True)
        state_seed.seed_task(d.parent, d.name, {"task": tid, "flow": flow, "status": status, "started": started,
                                                  "base_commit": self.base})
        if doc:
            (d / "investigation.md").write_text(DOC.format(base=self.base))
        return d

    def commit(self, name):
        (self.repo / "src" / name).write_text("x = 2\n")
        git(self.repo, "commit", "-q", "-am", f"change {name}")
        return git(self.repo, "rev-parse", "HEAD")

    def run_script(self, *args):
        r = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)
        return r.returncode, r.stdout

    def test_find_lists_a_tickets_investigations_newest_first(self):
        self.inv("INV-AV-12", started="2026-12-01 10:00")
        self.inv("INV-AV-12-2", started="2026-12-03 10:00", status="RUNNING")
        self.inv("INV-AV-123")  # another ticket
        self.inv("QA-AV-12", flow="QA")  # not an investigation
        code, out = self.run_script("find", self.tempo, "--ticket", "AV-12")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual([l.split()[1] for l in lines], ["INV-AV-12-2", "INV-AV-12"])
        self.assertIn("RUNNING", lines[0])
        self.assertEqual(self.run_script("find", self.tempo, "--ticket", "AV-99")[1].strip(), "INV: NIL")

    def test_fresh_at_its_own_base_and_when_no_cited_file_changed(self):
        d = self.inv("INV-AV-12")
        code, out = self.run_script("check", d, "--repo", self.repo, "--head", self.base)
        self.assertEqual((code, out.split()[:3]), (0, ["FROM:", "INV-AV-12", "FRESH"]))
        head = self.commit("other.py")
        code, out = self.run_script("check", d, "--repo", self.repo, "--head", head)
        self.assertEqual(code, 0)
        self.assertIn("FRESH", out)
        self.assertIn("1 commits since, none touches a cited file", out)

    def test_stale_names_each_answer_whose_file_changed(self):
        d = self.inv("INV-AV-12")
        self.commit("export.py")
        self.commit("auth.py")
        (self.repo / ".github" / "ci.yml").write_text("on: pull_request\n")
        git(self.repo, "commit", "-q", "-am", "ci")
        head = git(self.repo, "rev-parse", "HEAD")
        code, out = self.run_script("check", d, "--repo", self.repo, "--head", head)
        self.assertEqual(code, 0, out)
        lines = out.splitlines()
        self.assertRegex(lines[0], r"^FROM: INV-AV-12 STALE \w+\.\.\w+ 3 commits$")
        self.assertEqual(lines[1:], ["STALE: Q-1 src/export.py", "STALE: Q-2 src/auth.py", "STALE: Q-2 .github/ci.yml"])

    def test_a_renamed_or_deleted_cited_file_is_stale(self):
        d = self.inv("INV-AV-12")
        git(self.repo, "mv", "src/auth.py", "src/login.py")
        git(self.repo, "rm", "-q", ".github/ci.yml")
        git(self.repo, "commit", "-q", "-m", "move auth, drop ci")
        head = git(self.repo, "rev-parse", "HEAD")
        code, out = self.run_script("check", d, "--repo", self.repo, "--head", head)
        self.assertEqual(code, 0, out)
        self.assertIn("STALE", out.splitlines()[0])
        self.assertEqual(out.splitlines()[1:], ["STALE: Q-2 src/auth.py", "STALE: Q-2 .github/ci.yml"])

    def test_absolute_and_extensionless_citations_are_checked(self):
        d = self.inv("INV-AV-12")
        (self.repo / "Makefile").write_text("all:\n")
        git(self.repo, "add", "Makefile")
        git(self.repo, "commit", "-q", "-m", "makefile")
        self.base = git(self.repo, "rev-parse", "HEAD")
        state = json.loads((d / "state.json").read_text())
        state["base_commit"] = self.base
        state_seed.seed_task(d.parent, d.name, state)
        doc = DOC.format(base=self.base).replace(
            "Evidence: src/export.py:3", "Evidence: /Users/j/wt/INV-AV-12-base-read/src/export.py:3").replace(
            "Evidence: ./src/auth.py:9", "Evidence: Makefile:1, ./src/auth.py:9")
        (d / "investigation.md").write_text(doc)
        self.commit("export.py")
        (self.repo / "Makefile").write_text("all: build\n")
        git(self.repo, "commit", "-q", "-am", "make")
        head = git(self.repo, "rev-parse", "HEAD")
        code, out = self.run_script("check", d, "--repo", self.repo, "--head", head)
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines()[1:], ["STALE: Q-1 src/export.py", "STALE: Q-2 Makefile"])

    def test_cited_reads_every_citation_shape(self):
        sys.path.insert(0, str(SCRIPT.parent))
        self.addCleanup(sys.path.remove, str(SCRIPT.parent))
        import tempo_inv
        text = ("## 5 Answers\n- Q-1: FACT. x. Evidence: /Users/j/wt/T-1-base-read/src/auth.py:2\n"
                "- Q-2: FACT. y. Evidence: Makefile:12, Dockerfile:3 and `curl http://localhost:8080/x`\n"
                "- Q-3: FACT. z. Evidence: ./lib/a.ts:4\n")
        self.assertEqual(tempo_inv.cited(text), {"Q-1": ["/Users/j/wt/T-1-base-read/src/auth.py"],
                                                 "Q-2": ["Makefile", "Dockerfile"], "Q-3": ["lib/a.ts"]})
        self.assertEqual(tempo_inv.touched("/Users/j/wt/T-1-base-read/src/auth.py", {"src/auth.py", "auth.py"}),
                         "src/auth.py")
        self.assertIsNone(tempo_inv.touched("/Users/j/wt/x/src/auth.py", {"other/auth.py"}))

    def test_not_ready_when_unfinished_missing_or_not_an_investigation(self):
        cases = [(self.inv("INV-A", status="RUNNING"), "status RUNNING"), (self.inv("INV-B", doc=False), "no investigation.md"),
                 (self.inv("QA-C", flow="QA"), "not an investigation task"), (self.tempo / "INV-NONE", "not an investigation task")]
        for d, why in cases:
            code, out = self.run_script("check", d, "--repo", self.repo, "--head", self.base)
            self.assertEqual(code, 3, d)
            self.assertIn("NOT-READY", out)
            self.assertIn(why, out)

    def test_a_base_git_cannot_read_is_not_ready(self):
        d = self.inv("INV-AV-12")
        state = json.loads((d / "state.json").read_text())
        state["base_commit"] = "0" * 40
        state_seed.seed_task(d.parent, d.name, state)
        code, out = self.run_script("check", d, "--repo", self.repo, "--head", self.base)
        self.assertEqual(code, 3)
        self.assertIn("is not in", out)


if __name__ == "__main__":
    unittest.main()
