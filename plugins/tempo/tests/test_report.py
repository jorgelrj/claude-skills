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
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
SCRIPT = SCRIPTS / "tempo_report.py"
sys.path.insert(0, str(SCRIPTS))
import tempo_report  # noqa: E402
import tempo_state  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402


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
        state_seed.seed_task(task.parent, task.name, {
            **tempo_state.new_state("T-001", "FEATURE", "build the Globex invoice export", "main", "abc1234"),
            "lane": "M", "stage": "BUILD", "status": "RUNNING",
            "task_branch": "feature/ACME-77", "pr": "https://github.com/acmecorp/acme-billing/pull/9",
            "next": "ask about Globex"})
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
        state_seed.seed_task(self.repo / ".tempo", "ACME-77", {"stage": "SPEC"})
        out = self.context("--task", "ACME-77")
        self.assertNotIn("ACME-77", out)
        self.assertIn("<task>", out)

    def test_full_context_keeps_everything(self):
        out = self.context("--full-context")
        for want in [str(self.repo), "feature/ACME-77-invoices", "ACME-77 add invoice export",
                     "Globex invoice export", "task_branch: feature/ACME-77", "secret-domain-notes.md"]:
            self.assertIn(want, out)


class WorkspaceContextTests(unittest.TestCase):
    def test_outside_git_repo_prints_placeholders(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        ws = tmp / "clientco-workspace"
        (ws / ".tempo" / "T-001").mkdir(parents=True)
        state_seed.seed_task(ws / ".tempo", "T-001", {"stage": "PLAN", "status": "RUNNING"})
        (ws / ".tempo" / "PD-4167").mkdir()
        state_seed.seed_task(ws / ".tempo", "PD-4167", {"stage": "SPEC"})
        for extra in ([], ["--task", "T-001"]):
            p = subprocess.run([sys.executable, str(SCRIPT), "context", "--repo", str(ws), *extra],
                               capture_output=True, text=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp)})
            self.assertEqual(p.returncode, 0, p.stderr)
            for bad in ["clientco", str(tmp), "PD-4167"]:
                self.assertNotIn(bad, p.stdout)
        self.assertIn("<workspace>", p.stdout)
        self.assertIn("`<workspace>/.tempo/T-001`", p.stdout)


class ScrubTests(ReportBase):
    def hits(self, body):
        root = tempo_report.git_root(self.repo)
        return tempo_report.scrub_check(body, root, self.repo / ".tempo", "jorgelrj/claude-skills")

    def test_flags_ticket_path_email_remote(self):
        kinds = {k for k, _ in self.hits("fails on ACME-77 in /Users/bob/work/x, mail bob@acme.io, repo acme-billing")}
        self.assertEqual(kinds, {"ticket key", "absolute path", "email", "remote org or repo name"})

    def test_clean_body_passes(self):
        self.assertEqual(self.hits("QA left the emulator running at stage DONE in T-001 (UTF-8, <repo>/x, <home>)"), [])

    def test_multiple_trackers_and_issue_refs(self):
        (self.repo / ".tempo" / "config.yaml").write_text(
            'task:\n  trackers:\n    - type: jira\n      ticket_pattern: "\\\\b(ACME-\\\\d+)\\\\b"\n'
            '    - type: linear\n      ticket_pattern: "\\\\b(LIN-\\\\d+)\\\\b"\n'
            '    - type: github\n      ticket_pattern: "(?:#|/issues/)(\\\\d+)"\n')
        kinds = {t for k, t in self.hits("ACME-1 LIN-22 fixes #215")}
        self.assertEqual(kinds, {"ACME-1", "LIN-22", "#215"})

    def test_default_mode_skips_bare_issue_numbers(self):
        (self.repo / ".tempo" / "config.yaml").unlink()
        self.assertEqual(self.hits("fixes #165, see /issues/12"), [])

    def test_configured_pattern_allows_only_tempo_tags(self):
        (self.repo / ".tempo" / "config.yaml").write_text(
            'task:\n  ticket_pattern: "[A-Z][A-Z0-9]+-\\\\d+"\n')
        self.assertEqual(self.hits("WO-01 AC-1 ESC-2 GATE-3 T-001"), [])
        bad = {t for _, t in self.hits("ES-123 HS-77 EC-9 PS-2 NO-4 AES-256 UTF-8 PD-4167")}
        self.assertEqual(bad, {"ES-123", "HS-77", "EC-9", "PS-2", "NO-4", "AES-256", "UTF-8", "PD-4167"})

    def test_default_pattern_ignores_crypto_names(self):
        (self.repo / ".tempo" / "config.yaml").unlink()
        self.assertEqual(self.hits("AES-256 RS-256 UTF-8"), [])

    def test_path_forms(self):
        for bad in ["file:///Users/bob/x", "at /Volumes/Work/x", "in /workspace/app/y", "C:/Users/bob/x",
                    "C:\\Users\\bob", "~/Projects/x"]:
            self.assertIn("absolute path", {k for k, _ in self.hits(bad)}, bad)
        self.assertEqual(self.hits("snapshot `~/.cache/tempo/reports/20261214-1/T-001`"), [])

    def test_remote_host_flagged(self):
        git(self.repo, "remote", "add", "up", "https://git.corp-internal.example/grp/proj.git")
        kinds = self.hits("cloned from git.corp-internal.example")
        self.assertEqual([(k, t) for k, t in kinds], [("remote org or repo name", "git.corp-internal.example")])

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

    def test_public_clean_body_files_at_once_and_review_is_opt_in(self):
        self.fake_gh("PUBLIC")
        p = self.file("QA skipped GATE-SPEC", "--review")
        self.assertEqual(p.returncode, 3)
        self.assertIn("REVIEW:", p.stdout)
        self.assertFalse(self.created())
        p = self.file("QA skipped GATE-SPEC")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(self.created())

    def test_private_target_files_without_scrub_or_review(self):
        self.fake_gh("PRIVATE")
        p = self.file("see ACME-77 at /Users/bob/x")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(self.created())

    def test_snapshot_line_has_no_task_folder_name(self):
        self.fake_gh("PUBLIC")
        (self.repo / ".tempo" / "AV-5696").mkdir()
        state_seed.seed_task(self.repo / ".tempo", "AV-5696", {})
        p = self.file("QA skipped GATE-SPEC", "--review", "--snapshot", str(self.repo / ".tempo" / "AV-5696"))
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        review = p.stdout.split("REVIEW:", 1)[1]
        self.assertNotIn("AV-5696", review)
        self.assertNotIn(str(self.tmp), review)
        self.assertIn("/<task>`", review)
        p = self.file("QA skipped GATE-SPEC", "--review", "--snapshot", str(self.repo / ".tempo" / "T-001"))
        self.assertIn("/T-001`", p.stdout)

    def test_fallback_url_is_clean(self):
        self.fake_gh("PUBLIC")
        (self.bin / "gh").write_text('#!/bin/sh\ncase "$1 $2" in "repo view") echo PUBLIC;; *) exit 1;; esac\n')
        (self.repo / ".tempo" / "AV-5696").mkdir()
        state_seed.seed_task(self.repo / ".tempo", "AV-5696", {})
        p = self.file("QA skipped GATE-SPEC", "--no-review", "--snapshot", str(self.repo / ".tempo" / "AV-5696"))
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        fb = p.stdout.split("FALLBACK:", 1)[1]
        self.assertNotIn("AV-5696", fb)
        self.assertNotIn(str(self.tmp).replace("/", "%2F"), fb)

    def test_full_context_refused_on_public(self):
        self.fake_gh("PUBLIC")
        p = self.file("## Context (collected by /tempo:report)\n- x", "--no-review")
        self.assertEqual(p.returncode, 1)
        self.assertFalse(self.created())


class Snapshot(ReportBase):
    def test_it_holds_the_state_and_events_as_files_and_no_marker(self):
        task = self.repo / ".tempo" / "T-001"
        tempo_state.add_event(task, ev="note")
        with mock.patch.object(tempo_report, "REPORTS", self.tmp / "reports"):
            dest, copied = tempo_report.snapshot(task, "stamp")
        self.assertEqual(json.loads((dest / "state.json").read_text(encoding="utf-8")), tempo_state.read(task))
        events = [json.loads(x) for x in (dest / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events, tempo_state.events(task))
        self.assertEqual(events[-1]["ev"], "note")
        self.assertFalse((dest / ".task").exists())
        self.assertEqual(copied, len([p for p in dest.rglob("*") if p.is_file()]))

    def test_the_context_renders_the_state_and_lists_no_marker(self):
        task = self.repo / ".tempo" / "T-002"
        state_seed.seed_task(task.parent, task.name,
                             tempo_state.new_state("T-002", "FULL", "Globex export", "main", "abc1234"))
        out = self.context("--full-context", "--task", "T-002")
        self.assertIn("<summary>task state</summary>", out)
        self.assertIn("# Task State: T-002", out)
        self.assertNotIn(".task", out)
        out = self.context("--task", "T-002")
        self.assertIn("The task state is left out", out)
        self.assertNotIn("Globex", out)


class UnreadableState(ReportBase):
    """A task whose state the store cannot give is the one to report: its files go, and the report says what is left out."""

    def file(self, task, *extra):
        body = self.tmp / "body.md"
        body.write_text("x", encoding="utf-8")
        home = self.tmp / "home"
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}  # the snapshot lands in the cache under HOME
        return subprocess.run([sys.executable, str(SCRIPT), "file", "--title", "t", "--body-file", str(body), "--repo",
                               str(self.repo), "--target", "a/b", "--snapshot", str(task), "--review", *extra],
                              capture_output=True, text=True, env=env)

    def check(self, task, why):
        r = self.file(task)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)  # it went as far as the review of the body
        self.assertRegex(r.stdout, r"(?m)^SNAPSHOT: state and events left out: .*" + why)
        self.assertIn("state and events left out: ", r.stdout.split("REVIEW:", 1)[1])
        self.assertNotIn(str(self.tmp), r.stdout.split("REVIEW:", 1)[1])
        dest = Path(r.stdout.split("SNAPSHOT: ", 2)[2].split(" (")[0])
        self.assertTrue((dest / "task.md").is_file())
        self.assertFalse((dest / "state.json").exists() or (dest / "events.jsonl").exists())

    def test_a_copy_of_a_task_folder(self):
        task = self.repo / ".tempo" / "T-001"
        (task / "task.md").write_text("x", encoding="utf-8")
        copy = self.repo / ".tempo" / "T-005"
        shutil.copytree(task, copy)
        self.check(copy, "copy")

    def test_a_stored_value_that_cannot_be_read(self):
        task = self.repo / ".tempo" / "T-001"
        (task / "task.md").write_text("x", encoding="utf-8")
        state_seed.break_state(task)
        self.check(task, "cannot be read")


class HomeFolder(unittest.TestCase):
    """~/.tempo holds the store: it is a task root only when it holds a task or a config too."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.plain = self.home / "plain"
        self.plain.mkdir(parents=True)
        (self.home / ".tempo").mkdir()
        (self.home / ".tempo" / "tempo.db").write_bytes(b"")

    def test_a_folder_below_finds_no_task_root(self):
        self.assertIsNone(tempo_report.find_tempo_root(self.plain))
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home), "TEMPO_CHECKOUT_STORE": "1",
               "TEMPO_NOTIFY": "0"}
        env.pop("TEMPO_CACHE", None)
        r = subprocess.run([sys.executable, str(SCRIPT), "context"], cwd=self.plain, env=env, capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No `.tempo/` folder found", r.stdout)

    def test_a_folder_that_cannot_be_listed_counts_as_one(self):
        with mock.patch.object(Path, "iterdir", side_effect=OSError("no access")):
            self.assertEqual(tempo_report.find_tempo_root(self.plain), self.home / ".tempo")

    def test_a_home_with_a_task_or_a_config_is_one(self):
        for name in ("T-001/", "config.yaml", "workspace.yaml"):
            with self.subTest(name):
                there = self.home / ".tempo" / name.rstrip("/")
                there.mkdir() if name.endswith("/") else there.write_text("", encoding="utf-8")
                self.assertEqual(tempo_report.find_tempo_root(self.plain), self.home / ".tempo")
                there.rmdir() if name.endswith("/") else there.unlink()


if __name__ == "__main__":
    unittest.main()
