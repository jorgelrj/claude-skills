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
        home = str(self.tmp / "home")  # no test reads the real user config file
        env = mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home,
                                           "XDG_CONFIG_HOME": str(self.tmp / "xdg")})
        env.start()
        self.addCleanup(env.stop)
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


class ConfigFilePatterns(ReportBase):
    """The patterns of every config file that applies to the repo are added to the scrub."""

    def write(self, path, text, data=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if data is not None else text.encode("utf-8"))

    def pattern(self, prefix):
        return "task:\n  ticket_pattern: '\\b(%s_\\d+)\\b'\n" % prefix

    def config_files(self):
        return {"user": self.tmp / "xdg" / "tempo" / "config.yaml",
                "workspace": self.tmp / ".tempo" / "workspace.yaml",
                "local": self.repo / ".tempo" / "config.local.yaml",
                "package": self.repo / "packages" / "api" / ".tempo" / "config.yaml"}

    def keys(self, body, repo=None):
        repo = repo or self.repo
        hits = tempo_report.scrub_check(body, tempo_report.git_root(repo), tempo_report.find_tempo_root(repo),
                                        "o/r", start=repo)
        return {t for k, t in hits if k == "ticket key"}

    def run_file(self, body, repo=None):
        gh = self.tmp / "bin" / "gh"
        self.write(gh, "#!/bin/sh\necho PUBLIC\n")
        gh.chmod(0o755)
        bf = self.tmp / "body.md"
        bf.write_text(body, encoding="utf-8")
        env = {**os.environ, "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}"}
        p = subprocess.run([sys.executable, str(SCRIPT), "file", "--title", "t", "--body-file", str(bf),
                            "--target", "o/r", "--repo", str(repo or self.repo), "--dry-run"],
                           capture_output=True, text=True, env=env)
        self.assertNotIn("Traceback", p.stderr)
        return p

    def test_a_config_file_that_cannot_be_read_keeps_the_other_patterns(self):
        body = "repo_1 user_2 workspace_3 local_4 package_5"
        for broken in ("user", "workspace", "local", "package"):
            for how in ("missing", "folder", "no permission", "not utf-8"):
                with self.subTest(file=broken, how=how):
                    files = self.config_files()
                    self.write(self.repo / ".tempo" / "config.yaml", self.pattern("repo"))
                    for name, path in files.items():
                        self.write(path, self.pattern("user" if name == "user" else name))
                    text = self.pattern(broken)
                    want = {"repo_1", "user_2", "workspace_3", "local_4", "package_5"}
                    gone = {"user": "user_2", "workspace": "workspace_3", "local": "local_4",
                            "package": "package_5"}[broken]
                    path = files[broken]
                    if how == "not utf-8":
                        self.write(path, "", data=b"# caf\xe9\n" + text.encode("utf-8"))
                    elif how == "no permission":
                        path.chmod(0)
                        if os.access(path, os.R_OK):
                            path.chmod(0o644)
                            self.skipTest("chmod 000 does not stop a read here")
                        want.discard(gone)
                    else:
                        path.unlink()
                        if how == "folder":
                            path.mkdir()
                        want.discard(gone)
                    p = self.run_file(body)
                    if path.is_dir():
                        path.rmdir()
                    elif path.exists():
                        path.chmod(0o644)
                    self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                    found = {x.split("ticket key: ")[1] for x in p.stdout.splitlines() if "ticket key: " in x}
                    self.assertEqual(found, want)

    def test_the_repo_config_that_is_not_utf_8_keeps_its_pattern(self):
        self.write(self.repo / ".tempo" / "config.yaml", "",
                   data=b"# caf\xe9\n" + self.pattern("repo").encode("utf-8"))
        self.write(self.config_files()["user"], self.pattern("user"))
        p = self.run_file("repo_1 user_2")
        self.assertIn("SCRUB: ticket key: repo_1", p.stdout)
        self.assertIn("SCRUB: ticket key: user_2", p.stdout)

    def test_a_pattern_elsewhere_adds_to_the_default_shape(self):
        (self.repo / ".tempo" / "config.yaml").unlink()
        self.write(self.config_files()["user"], self.pattern("user"))
        self.assertEqual(self.keys("user_3 ACME-77 UTF-8 #165 T-001"), {"user_3", "ACME-77"})

    def test_trailing_comment_and_null(self):
        user = self.config_files()["user"]
        (self.repo / ".tempo" / "config.yaml").unlink()
        self.write(user, 'task:\n  ticket_pattern: "\\\\b(user_\\\\d+)\\\\b"  # jira\n')
        self.assertEqual(self.keys("user_3 ACME-77"), {"user_3", "ACME-77"})
        for null in ("", "  ", "null", "~", "''", "null  # none", "# none", "'x*'"):
            with self.subTest(null):
                self.write(user, f"task:\n  ticket_pattern: {null}\n")
                self.assertEqual(self.keys("the null value, ACME-77"), {"ACME-77"})
        self.write(user, self.pattern("user"))
        for null in ("", "null", "~", "null  # none", "# none"):
            with self.subTest(repo=null):
                self.write(self.repo / ".tempo" / "config.yaml", f"task:\n  ticket_pattern: {null}\n")
                self.assertLessEqual({"user_3", "ACME-77"}, self.keys("user_3 ACME-77"))
        self.write(self.repo / ".tempo" / "config.yaml", "task:\n  ticket_pattern: [A-Z]+-\\d+  # jira\n")
        self.assertEqual(self.keys("ABC-12"), {"ABC-12"})

    def test_a_comment_that_breaks_the_value_as_written_keeps_the_default_shape(self):
        for comment in ("# jira (*)", "# jira :("):
            with self.subTest(comment):
                self.write(self.repo / ".tempo" / "config.yaml",
                           f'task:\n  ticket_pattern: "\\\\b(ACME-\\\\d+)\\\\b"  {comment}\n')
                self.assertEqual(self.keys("ACME-1 OTHER-12"), {"ACME-1", "OTHER-12"})

    def test_other_yaml_forms_add_their_pattern(self):
        forms = {"flow map": r"task: {ticket_pattern: '\b(user_\d+)\b'}",
                 "flow map in a list": r"""  - {type: jira, "ticket_pattern": "\\b(user_\\d+)\\b"}  # jira""",
                 "trackers in one line": r"task: {trackers: [{type: jira, ticket_pattern: '\b(user_\d+)\b'}]}",
                 "double-quoted key": "task:\n  " + r""""ticket_pattern": '\b(user_\d+)\b'""",
                 "single-quoted key": "task:\n  " + r"""'ticket_pattern': '\b(user_\d+)\b'  # jira""",
                 "plain value before a comment": r"task: {ticket_pattern: user_\d+ # jira}",
                 "'' escape": "task:\n  " + r"""ticket_pattern: '\b(user''?_?\d+)\b'"""}
        user, own = self.config_files()["user"], self.repo / ".tempo" / "config.yaml"
        for name, text in forms.items():
            with self.subTest(name, file="user"):
                own.unlink(missing_ok=True)
                self.write(user, text + "\n")
                self.assertEqual(self.keys("user_3 ACME-77"), {"user_3", "ACME-77"})
            with self.subTest(name, file="repo"):
                user.unlink()
                self.write(own, text + "\n")
                self.assertEqual(self.keys("user_3 ACME-77"), {"user_3", "ACME-77"})

    def test_a_pattern_that_can_match_nothing_still_flags_what_it_does_match(self):
        self.write(self.config_files()["user"], "task:\n  ticket_pattern: '(?:user_\\d+)?'\n")
        self.assertEqual(self.keys("see user_3 and ACME-77"), {"user_3", "ACME-77"})

    def test_a_package_run_keeps_the_default_shape_when_the_tops_value_compiles_only_without_its_comment(self):
        self.write(self.repo / ".tempo" / "config.yaml",
                   'task:\n  ticket_pattern: "\\\\b(user_\\\\d+)\\\\b"  # jira (*)\n')
        package = self.config_files()["package"]
        self.write(package, self.pattern("package"))
        p = self.run_file("package_5 OTHER-12", package.parents[1])
        self.assertIn("SCRUB: ticket key: OTHER-12", p.stdout)

    def test_the_repo_pattern_that_matches_nothing_still_refuses_the_body(self):
        self.write(self.repo / ".tempo" / "config.yaml", "task:\n  ticket_pattern: 'x*'\n")
        p = self.run_file("ACME-77")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("SCRUB: ticket key: ", p.stdout)

    def test_a_package_pattern_does_not_drop_the_default_shape_of_the_repo(self):
        (self.repo / ".tempo" / "config.yaml").unlink()
        package = self.config_files()["package"]
        self.write(package, self.pattern("package"))
        self.assertEqual(self.keys("package_5 ACME-77", package.parents[1]), {"package_5", "ACME-77"})

    def test_a_linked_worktree_reads_the_main_checkouts_local_file(self):
        self.write(self.config_files()["local"], self.pattern("local"))
        worktree = self.tmp / "linked"
        git(self.repo, "worktree", "add", "-q", str(worktree))
        p = self.run_file("local_4", worktree)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("SCRUB: ticket key: local_4", p.stdout)

    def test_it_needs_the_standard_library_only(self):
        blocked = self.tmp / "blocked"
        for name in ("yaml", "jsonschema"):
            self.write(blocked / f"{name}.py", "raise ImportError('blocked')\n")
        self.write(self.config_files()["user"], self.pattern("user"))
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(blocked)}):
            p = self.run_file("user_3 ACME-77")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn("ModuleNotFoundError", p.stderr)
        self.assertIn("SCRUB: ticket key: ACME-77", p.stdout)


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
