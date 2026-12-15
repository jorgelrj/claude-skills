"""Tests for tempo_report.py: safe-by-default context, the scrub check, the visibility gate.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders; gh is never called (a fake `gh` on PATH, or none).
"""
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
SCRIPT = SCRIPTS / "tempo_report.py"
sys.path.insert(0, str(SCRIPTS))
import tempo_report  # noqa: E402


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b.c",
                        "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@b.c"})


class ReportBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "acme-billing"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "feature/ACME-77-invoices")
        git(self.repo, "remote", "add", "origin", "git@github.com:acmecorp/acme-billing.git")
        (self.repo / "f.txt").write_text("x")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "ACME-77 add invoice export for Globex")
        task = self.repo / ".tempo" / "T-001"
        task.mkdir(parents=True)
        (task / "state.json").write_text(json.dumps({
            "flow": "FEATURE", "lane": "M", "stage": "BUILD", "status": "RUNNING",
            "task_branch": "feature/ACME-77", "pr": "https://github.com/acmecorp/acme-billing/pull/9",
            "next": "ask about Globex"}))
        (task / "state.md").write_text("Request: build the Globex invoice export\n")
        (task / "secret-domain-notes.md").write_text("x")
        (self.repo / ".tempo" / "config.yaml").write_text('task:\n  ticket_pattern: "\\\\b(ACME-\\\\d+)\\\\b"\n')

    def context(self, *extra):
        p = subprocess.run([sys.executable, str(SCRIPT), "context", "--repo", str(self.repo), *extra],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout


class ContextTests(ReportBase):
    def test_default_has_no_project_data(self):
        out = self.context()
        for bad in [str(self.repo), str(Path.home()), "acme", "Globex", "ACME-77", "invoice",
                    "state.md text", "secret-domain", "feature/"]:
            self.assertNotIn(bad, out)
        if platform.node():
            self.assertNotIn(platform.node(), out)
        self.assertIn("T-001", out)
        self.assertIn("stage: BUILD", out)
        self.assertIn("<repo>", out)
        self.assertNotIn("task_branch", out)
        self.assertNotIn("pr:", out)

    def test_default_hides_ticket_named_task_folder(self):
        (self.repo / ".tempo" / "ACME-77").mkdir()
        (self.repo / ".tempo" / "ACME-77" / "state.json").write_text('{"stage": "SPEC"}')
        out = self.context("--task", "ACME-77")
        self.assertNotIn("ACME-77", out)
        self.assertIn("<task>", out)

    def test_full_context_keeps_everything(self):
        out = self.context("--full-context")
        for want in [str(self.repo), "feature/ACME-77-invoices", "ACME-77 add invoice export",
                     "Globex invoice export", "task_branch: feature/ACME-77", "secret-domain-notes.md"]:
            self.assertIn(want, out)


class ScrubTests(ReportBase):
    def hits(self, body):
        root = tempo_report.git_root(self.repo)
        return tempo_report.scrub_check(body, root, self.repo / ".tempo", "jorgelrj/claude-skills")

    def test_flags_ticket_path_email_remote(self):
        kinds = {k for k, _ in self.hits("fails on ACME-77 in /Users/bob/work/x, mail bob@acme.io, repo acme-billing")}
        self.assertEqual(kinds, {"ticket key", "absolute path", "email", "remote org or repo name"})

    def test_clean_body_passes(self):
        self.assertEqual(self.hits("QA left the emulator running at stage DONE in T-001 (UTF-8, <repo>/x, <home>)"), [])

    def test_redact_placeholders(self):
        txt = tempo_report.redact(f"{tempo_report.HOME}/a {tempo_report.PLUGIN_ROOT}/b", self.repo)
        self.assertEqual(txt, "<home>/a <plugin>/b")


class FileTests(ReportBase):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "gh.log"

    def fake_gh(self, visibility):
        gh = self.bin / "gh"
        gh.write_text(f"""#!/bin/sh
echo "$@" >> {self.log}
case "$1 $2" in
  "repo view") echo {visibility};;
  "auth status") exit 0;;
  "issue create") echo https://github.com/x/y/issues/1;;
esac
""")
        gh.chmod(0o755)

    def file(self, body, *extra):
        bf = self.tmp / "body.md"
        bf.write_text(body)
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.tmp / "home")}
        return subprocess.run([sys.executable, str(SCRIPT), "file", "--title", "QA: left it running",
                               "--body-file", str(bf), "--target", "o/r", "--repo", str(self.repo), *extra],
                              capture_output=True, text=True, env=env)

    def created(self):
        return self.log.exists() and "issue create" in self.log.read_text()

    def test_public_dirty_body_blocked(self):
        self.fake_gh("PUBLIC")
        p = self.file("see ACME-77 at /Users/bob/x", "--no-review")
        self.assertEqual(p.returncode, 1)
        self.assertIn("SCRUB: ticket key: ACME-77", p.stdout)
        self.assertFalse(self.created())

    def test_public_clean_body_needs_review_then_files(self):
        self.fake_gh("PUBLIC")
        p = self.file("QA skipped GATE-SPEC")
        self.assertEqual(p.returncode, 3)
        self.assertIn("REVIEW:", p.stdout)
        self.assertFalse(self.created())
        p = self.file("QA skipped GATE-SPEC", "--no-review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(self.created())

    def test_private_target_files_without_scrub_or_review(self):
        self.fake_gh("PRIVATE")
        p = self.file("see ACME-77 at /Users/bob/x")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(self.created())

    def test_full_context_refused_on_public(self):
        self.fake_gh("PUBLIC")
        p = self.file("## Context (collected by /tempo:report)\n- x", "--no-review")
        self.assertEqual(p.returncode, 1)
        self.assertFalse(self.created())


if __name__ == "__main__":
    unittest.main()
