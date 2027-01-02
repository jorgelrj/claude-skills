"""Tests for tempo_evidence.py (QA evidence posted to the PR) against a stub gh that plays the git data API.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import base64
import codecs
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
SCRIPT = SCRIPTS / "tempo_evidence.py"
sys.path.insert(0, str(SCRIPTS))
import tempo_evidence  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

# The stub plays gh: `pr comment --help` (without --attach when $STUB/noattach exists), `repo view`, `pr comment`
# (saves the body, the attached files and its working directory to post.json, fails when an attached file does not
# exist, and keeps what GitHub would store in comment.json), the PR's comments (comments.json; comments.err makes
# reading them fail), and one comment read or updated by id (comment.json; patch.err makes the update fail).
# `pr comment` matches a body reference to an attached file as gh does: both sides made absolute the way Go does
# (from $PWD when it names the working directory, else the OS's own name for it), the body file's folder tried first.
# $STUB/oldgh plays gh 2.100 (the working directory only); $STUB/norewrite a gh that matches none; $STUB/noappend
# one that also appends nothing.
GH = r"""#!/usr/bin/env python3
import json, os, re, sys, pathlib
d, a = pathlib.Path(os.environ["STUB"]), sys.argv[1:]
with open(d / "calls.txt", "a") as f:
    f.write(" ".join(a) + "\n")
def go_abs(p):
    if os.path.isabs(p):
        return os.path.normpath(p)
    pwd = os.environ.get("PWD", "")
    wd = pwd if os.path.isabs(pwd) and os.path.isdir(pwd) and os.path.samefile(pwd, ".") else os.getcwd()
    return os.path.normpath(os.path.join(wd, p))
if a[:2] == ["pr", "comment"] and "--help" in a:
    print("FLAGS\n" + ("" if (d / "noattach").exists() else "      --attach file   Attach an image or video file\n")
          + "  -F, --body-file file"); sys.exit(0)
if a[:2] == ["repo", "view"]:
    print("https://github.com/o/r"); sys.exit(0)
if a[:2] == ["pr", "comment"]:
    files = [a[k + 1] for k, x in enumerate(a) if x == "--attach"]
    for f in files:
        if not pathlib.Path(f).is_file():
            sys.stderr.write(f"no such file {f}\n"); sys.exit(1)
    bf = a[a.index("--body-file") + 1]
    body = pathlib.Path(bf).read_text()
    (d / "post.json").write_text(json.dumps({"pr": a[2], "body": body, "attach": files, "cwd": os.getcwd()}))
    urls = {go_abs(f): f"https://github.com/user-attachments/assets/{i}" for i, f in enumerate(files)}
    used = set()
    def rewrite(m):
        if (d / "norewrite").exists() or (d / "noappend").exists() or m.group(2).startswith("https://"):
            return m.group(0)
        dirs = ([] if (d / "oldgh").exists() else [os.path.dirname(bf)]) + [""]
        for p in [go_abs(os.path.join(x, m.group(2))) for x in dirs]:
            if p in urls:
                used.add(p)
                return f"![{m.group(1)}]({urls[p]})"
        return m.group(0)
    # gh rewrites no reference inside a fenced block or inline code
    pieces = re.split(r"(?ms)(^```.*?^```[ \t]*$|`[^`\n]+`)", body)
    stored = "".join(p if k % 2 else re.sub(r"!\[([^\]\n]*)\]\(([^)\s]+)\)", rewrite, p)
                     for k, p in enumerate(pieces))
    if not (d / "noappend").exists():
        for f in files:
            if go_abs(f) not in used:
                stem = pathlib.Path(f).stem
                url = urls[go_abs(f)]
                stored = stored.rstrip() + "\n\n" + (url if f.endswith((".mp4", ".mov", ".webm")) else f"![{stem}]({url})")
    (d / "comment.json").write_text(json.dumps({"body": stored}))
    print("https://github.com/o/r/pull/7#issuecomment-1"); sys.exit(0)
if a[0] == "api" and "/issues/comments/1" in " ".join(a):
    if "PATCH" in a:
        if (d / "patch.err").exists():
            sys.stderr.write("gh: Forbidden (HTTP 403)\n"); sys.exit(1)
        assert a[a.index("--input") + 1] == "-"
        (d / "comment.json").write_text(sys.stdin.read())
    print((d / "comment.json").read_text()); sys.exit(0)
if a[:2] == ["api", "graphql"]:
    if (d / "graphql.err").exists():
        sys.stderr.write("gh: Resource not accessible (HTTP 403)\n"); sys.exit(1)
    assert "minimizeComment" in a[-1] and "classifier:OUTDATED" in a[-1]
    with open(d / "hidden.txt", "a") as f:
        f.write(next(x[3:] for x in a if x.startswith("id=")) + "\n")
    print("{}"); sys.exit(0)
if a[0] == "api" and "/issues/" in " ".join(a) and "@json" in a[-1]:
    if (d / "series.err").exists():
        sys.stderr.write("gh: Server Error (HTTP 502)\n"); sys.exit(1)
    p = d / "comments.json"
    for c in json.loads(p.read_text()) if p.exists() else []:
        n = int(c["html_url"].partition("issuecomment-")[2] or 0)
        print(json.dumps([n, f"IC_{n}", c["body"][:120]], ensure_ascii=False))   # as gojq's @json
    sys.exit(0)
if a[0] == "api" and "/issues/" in " ".join(a):
    if (d / "comments.err").exists():
        sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
    p = d / "comments.json"
    marker = a[a.index("--jq") + 1].split('contains("')[1].split('")')[0]
    for c in json.loads(p.read_text()) if p.exists() else []:
        if marker in c["body"]: print(c["html_url"])
    sys.exit(0)
sys.stderr.write("unexpected gh call: " + " ".join(a) + "\n")
sys.exit(2)
"""

REPORT = """# QA Report: T-004 / R2
Inputs: spec.md, integration.md · Issued by: qa

## 1 Scope
- Branch: feat/PD-9-login at 0123456789abcdef0123 (tree fedcba9876543210)
- Criteria source: spec.md §3

## 2 Environment
- Stack started: api `DATABASE_URL=postgres://app:hunter2@localhost/db npm run dev`, ready on "listening"
- Devices and browsers: Chromium 131, 1280x800
- Data: seed demo, account qa@example.com / password=Sup3rSecret
- Design reference: NIL

## 3 Criteria results
- AC-1: PASS. Method: LIVE-API. Steps: curl -sS -i -X POST localhost:3000/login. Observed: 200 with a token. Evidence: qa/AC-1.http.txt. Supporting: login.test.ts
- AC-2: PASS. Method: LIVE-WEB + DESIGN. Steps: open /login, sign in as @admin. Observed: the dashboard shows the user's name, as #12 asked.
  Evidence: qa/AC-2.png, qa/AC-2.console.txt. Supporting: NIL
- AC-3: PASS. Method: TEST (refactor). Steps: ran the unit test. Observed: 4 passed. Evidence: run R12 TREE abc123. Supporting: NIL
- DW-1: PASS. By: AC-1, AC-2. Observed: sign-in works end to end

## 4 Regression check
- Integrate at 0123456789, bars FULL: PASS. NIL

## 5 Failures returned to build
- NIL

## 6 Result
PASS. PASS only when every criterion is PASS with its saved evidence file and every Done-when step is PASS or STAGE.
"""

SPEC = """## 3 Acceptance criteria
- [AC-1] WHEN a user posts valid credentials, the system shall return a token generated for the user. Test: login.test.ts. Live: API /login
- [AC-2] WHEN a user signs in, the system shall show the dashboard with their name. Test: e2e. Live: WEB /login
- [AC-3] WHEN the session module loads, the system shall behave as before. Test: unit. Live: NONE (refactor: same API)
"""
TASK = "## 4 Clarity\n- DW-1: users can sign in\n"
SECRETS = ("a1b2c3d4e5f6g7h8", "sid=xyz", "eyJhbGciOiJIUzI1NiJ9", "hunter2", "Sup3rSecret")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.stub = self.tmp / "stub"
        self.stub.mkdir()
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "gh").write_text(GH)
        (bin_ / "gh").chmod(0o755)
        self.env = {**os.environ, "STUB": str(self.stub), "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.task = self.repo / ".tempo" / "T-004"
        (self.task / "qa" / "design").mkdir(parents=True)
        state_seed.seed_task(self.task.parent, self.task.name, {"task_branch": "feat/PD-9-login"})
        (self.task / "qa-r2.md").write_text(REPORT)
        (self.task / "spec.md").write_text(SPEC)
        (self.task / "task.md").write_text(TASK)
        self.qa("AC-1.http.txt",
                "POST /login HTTP/1.1\nAuthorization: Bearer a1b2c3d4e5f6g7h8\n  Cookie: sid=xyz\n\n"
                'HTTP/1.1 200 OK\n\n{"token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlMTIz", "name": "Ana"}\n')
        (self.task / "qa" / "AC-2.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        self.qa("AC-2.console.txt", f"no errors\nloaded from {Path.home()}/Projects/app\n")
        (self.task / "qa" / "design" / "AC-2-F-1-side.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 64)
        self.out = self.task / "qa" / "pr-comment-r2.md"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def qa(self, name, text):
        (self.task / "qa" / name).write_text(text)

    def cite(self, *names):
        """Make AC-3 cite these qa/ files."""
        (self.task / "qa-r2.md").write_text(REPORT.replace("Evidence: run R12 TREE abc123", "Evidence: " + ", ".join(f"qa/{n}" for n in names)))

    def run_script(self, *args):
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout

    def render(self, *extra, report="qa-r2.md"):
        return self.run_script("render", "--repo", str(self.repo), "--task", str(self.task),
                               "--report", str(self.task / report), "--criteria", str(self.task / "spec.md"),
                               "--criteria", str(self.task / "task.md"), "--out", str(self.out), *extra)

    def posted(self):
        return json.loads((self.stub / "post.json").read_text())


class Render(Base):
    def test_writes_the_comment_with_local_references(self):
        code, out = self.render()
        self.assertEqual(code, 0, out)
        self.assertIn("ATTACH: 2  LEAKS: 0", out)
        body = self.out.read_text()
        self.assertTrue(body.startswith("<!-- qa-evidence "))
        self.assertIn("## QA: PASS, 3 of 3 criteria (round 2)", body)
        self.assertIn("> WHEN a user signs in, the system shall show the dashboard with their name.", body)
        self.assertIn("> WHEN a user posts valid credentials, the system shall return a token generated for the user.", body)
        self.assertIn("> users can sign in", body)
        self.assertIn("![AC-2 AC-2.png](AC-2.png)", body)  # relative to the body file, for gh --attach to rewrite
        self.assertIn("![AC-2 design/AC-2-F-1-side.png](design/AC-2-F-1-side.png)", body)  # the + DESIGN side-by-side
        self.assertIn("<details><summary><code>AC-1.http.txt</code></summary>", body)
        self.assertIn("Evidence:** run R12 TREE abc123", body)
        self.assertIn("### Regression", body)
        self.assertNotIn("T-004", body)
        self.assertNotIn("https://", body)  # no link anywhere: nothing was uploaded
        self.assertFalse((self.stub / "calls.txt").exists())  # render calls no gh at all

    def test_secrets_and_home_never_leave(self):
        self.render()
        body = self.out.read_text()
        for secret in SECRETS + (str(Path.home()),):
            self.assertNotIn(secret, body)
        self.assertIn("Authorization: <redacted>", body)
        self.assertIn("  Cookie: <redacted>", body)
        self.assertIn('"token": "<redacted>"', body)
        self.assertIn("~/Projects/app", body)
        self.assertIn("Chromium 131", body)

    def test_mentions_and_issue_links_are_quiet(self):
        self.render()
        body = self.out.read_text()
        self.assertIn("as @​admin", body)
        self.assertIn("as #​12 asked", body)
        self.assertIn("postgres://<redacted>@localhost/db", body)  # not a mention

    def test_leaks_in_an_excerpt_are_named_and_past_it_stay_local(self):
        self.qa("AC-3.txt", "see WO-02 first\n" + "\n".join(f"line {n}" for n in range(60)) + "\nthen ESC-1\n")
        self.cite("AC-3.txt")
        code, out = self.render()
        self.assertEqual(code, 3, out)
        self.assertIn("LEAK: body: see WO-02 first", out)
        self.assertNotIn("ESC-1", self.out.read_text())  # past the excerpt: it never leaves

    def test_local_paths_become_names(self):
        wt = self.repo / ".tempo" / "worktrees" / "T-004-int"
        self.qa("AC-3.txt", f"rootdir: {wt}/app\nconfig {self.repo}/pytest.ini\ncache /tmp/x/.tempo/cache/T-004/y\n")
        self.cite("AC-3.txt")
        code, out = self.render("--worktree-root", ".tempo/worktrees")
        self.assertEqual(code, 0, out)
        body = self.out.read_text()
        self.assertIn("rootdir: <worktree>/app", body)
        self.assertIn("config <repo>/pytest.ini", body)
        self.assertIn("cache <local path>", body)
        self.assertNotIn("T-004", body)

    def test_text_cut_at_4096_and_utf16_are_redacted(self):
        har = "x" * 4095 + "é" + '\n{"name": "Cookie", "value": "sid=SESSIONSECRET"}\nAuthorization: Bearer SECRETTOKEN123456\n'
        (self.task / "qa" / "AC-3.har").write_text(har, encoding="utf-8")
        (self.task / "qa" / "AC-3.ps.txt").write_bytes(codecs.BOM_UTF16_LE + "Authorization: Bearer PSTOKEN1234567\n".encode("utf-16-le"))
        self.cite("AC-3.har", "AC-3.ps.txt")
        with mock.patch.object(tempo_evidence, "EXCERPT_CHARS", 10000):
            argv = ["render", "--repo", str(self.repo), "--task", str(self.task), "--report", str(self.task / "qa-r2.md"),
                    "--out", str(self.out)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(tempo_evidence.main(argv), 0)
        body = self.out.read_text()
        for secret in ("SESSIONSECRET", "SECRETTOKEN123456", "PSTOKEN1234567"):
            self.assertNotIn(secret, body)
        self.assertIn('"value": "<redacted>"', body)
        self.assertIn("Authorization: <redacted>", body)

    def test_other_types_stay_local(self):
        (self.task / "qa" / "AC-3.zip").write_bytes(b"PK\x03\x04\x00\x00Authorization: Bearer ZIPTOKEN12345")
        (self.task / "qa" / "AC-3.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
        self.cite("AC-3.zip", "AC-3.webp")
        code, out = self.render()
        self.assertEqual(code, 0, out)
        self.assertIn("SKIPPED: qa/AC-3.zip (not text", out)
        self.assertIn("SKIPPED: qa/AC-3.webp (not text", out)
        body = self.out.read_text()
        self.assertNotIn("ZIPTOKEN", body)
        self.assertIn("`AC-3.zip` (kept local: not attached)", body)

    def test_video_is_a_player_and_large_files_stay_local(self):
        (self.task / "qa" / "AC-3.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
        with open(self.task / "qa" / "AC-3-big.png", "wb") as f:
            f.truncate(tempo_evidence.MAX_ATTACH + 1)
        self.cite("AC-3.mp4", "AC-3-big.png")
        code, out = self.render()
        self.assertEqual(code, 0, out)
        self.assertIn("SKIPPED: qa/AC-3-big.png (10 MB, over GitHub's 10 MB)", out)
        self.assertIn("ATTACH: 3", out)
        body = self.out.read_text()
        self.assertIn("\n![](AC-3.mp4)\n", body)
        self.assertIn("`AC-3-big.png` (kept local: 10 MB, over GitHub's 10 MB)", body)

    def test_past_the_files_gh_attaches(self):
        argv = ["render", "--repo", str(self.repo), "--task", str(self.task), "--report", str(self.task / "qa-r2.md"),
                "--out", str(self.out)]
        buf = io.StringIO()
        with mock.patch.object(tempo_evidence, "MAX_FILES", 1), redirect_stdout(buf):
            self.assertEqual(tempo_evidence.main(argv), 0)
        self.assertIn("SKIPPED: qa/design/AC-2-F-1-side.png (past the 1 files gh attaches", buf.getvalue())
        self.assertIn("ATTACH: 1", buf.getvalue())

    def test_joint_report_shows_each_repos_head(self):
        joint = REPORT.replace("# QA Report: T-004 / R2", "# QA Report: T-004 / R1").replace(
            "- Branch: feat/PD-9-login at 0123456789abcdef0123 (tree fedcba9876543210)",
            "- api: Branch: feat/PD-9-api at aaaaaaaaaaaa (tree 1)\n- web: Branch: feat/PD-9-web at bbbbbbbbbbbb (tree 2)")
        (self.task / "qa-joint-r1.md").write_text(joint)
        code, out = self.render("--task-branch", "feat/PD-9-web", report="qa-joint-r1.md")
        self.assertEqual(code, 0, out)
        body = self.out.read_text()
        self.assertIn("## Joint QA: PASS", body)
        self.assertIn("Checked on `bbbbbbbbbb` of `feat/PD-9-web`", body)

    def test_joint_report_of_repos_on_one_branch_name(self):
        # #430: one ticket gives every repo the same branch name; each repo's comment rests on its own commit.
        def commit(repo, name):
            git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run([*git, "init", "-q"], check=True)
            (repo / name).write_text(name)
            subprocess.run([*git, "add", name], check=True)
            subprocess.run([*git, "commit", "-q", "-m", name], check=True)
            return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        api = self.tmp / "api"
        api.mkdir()
        heads = {api: commit(api, "api.txt"), self.repo: commit(self.repo, "web.txt")}
        (self.task / "qa-joint-r1.md").write_text(REPORT.replace("/ R2", "/ R1").replace(
            "- Branch: feat/PD-9-login at 0123456789abcdef0123 (tree fedcba9876543210)",
            f"- api: Branch: feat/PD-9 at {heads[api]} (tree 1)\n- web: Branch: feat/PD-9 at {heads[self.repo]} (tree 2)"))
        for repo, head in heads.items():
            code, out = self.render("--task-branch", "feat/PD-9", "--repo", str(repo), "--head", head,
                                    report="qa-joint-r1.md")
            self.assertEqual(code, 0, out)
            self.assertIn(f"Checked on `{head[:10]}` of `feat/PD-9`", self.out.read_text())
        moved = commit(self.repo, "more.txt")  # code QA did not see: still refused, with the repo's own commit
        code, out = self.render("--task-branch", "feat/PD-9", "--head", moved, report="qa-joint-r1.md")
        self.assertEqual(code, 2)
        self.assertIn(f"QA checked {heads[self.repo][:10]}", out)

    def test_a_fail_report_is_not_posted(self):
        (self.task / "qa-r2.md").write_text(REPORT.replace("## 6 Result\nPASS.", "## 6 Result\nFAIL."))
        code, out = self.render()
        self.assertEqual(code, 2)
        self.assertIn("ERROR: qa-r2.md is FAIL", out)
        self.assertFalse(self.out.exists())

    def test_a_standalone_report_is_posted_whatever_its_result(self):
        """/tempo:qa (orchestrator 12.10): a FAIL is the report Jorge asked to post, marked as a report only."""
        fail = REPORT.replace("- AC-3: PASS. Method: TEST (refactor)", "- AC-3: FAIL. Method: TEST (refactor)").replace(
            "## 6 Result\nPASS.", "## 6 Result\nFAIL.")
        (self.task / "qa-r2.md").write_text(fail)
        code, out = self.render("--standalone", "--task-branch", "feat/someone-else")
        self.assertEqual(code, 0, out)
        body = self.out.read_text()
        self.assertIn("## QA report: FAIL, 2 of 3 criteria pass (round 2)", body)
        self.assertIn("Report only: nothing was changed on this branch.", body)
        self.assertIn("### AC-3: FAIL", body)
        self.assertIn("`feat/someone-else`", body)
        self.assertNotIn("T-004", body)
        for secret in SECRETS:
            self.assertNotIn(secret, body)
        (self.task / "qa-r2.md").write_text(REPORT)
        self.render("--standalone")
        self.assertIn("## QA report: PASS, 3 of 3 criteria pass (round 2)", self.out.read_text())

    def test_a_standalone_report_has_its_own_marker(self):
        """/tempo:qa --post must not find the owning task's QA comment, or an earlier /tempo:qa, at the same head."""
        def first_line():
            return self.out.read_text().splitlines()[0]
        self.assertEqual(self.render("--task-branch", "feat/PD-9-login")[0], 0)
        task_marker = first_line()
        self.assertEqual(self.render("--standalone", "--task-branch", "feat/PD-9-login")[0], 0)
        qa_marker = first_line()
        self.assertRegex(qa_marker, r"^<!-- qa-evidence [0-9a-f]{16} -->$")
        self.assertNotEqual(task_marker, qa_marker)
        self.render("--standalone", "--task-branch", "feat/PD-9-login")
        self.assertEqual(first_line(), qa_marker)   # the same QA rendered again stays idempotent
        second = self.repo / ".tempo" / "QA-PD-9-2"
        shutil.copytree(self.task, second)
        code, out = self.run_script("render", "--repo", str(self.repo), "--task", str(second), "--report",
                                    str(second / "qa-r2.md"), "--criteria", str(second / "spec.md"), "--task-branch",
                                    "feat/PD-9-login", "--out", str(second / "qa" / "c.md"), "--standalone")
        self.assertEqual(code, 0, out)
        self.assertNotIn((second / "qa" / "c.md").read_text().splitlines()[0], (task_marker, qa_marker))

    def test_missing_file(self):
        (self.task / "qa" / "AC-2.console.txt").unlink()
        code, out = self.render()
        self.assertEqual(code, 0, out)
        self.assertIn("MISSING: qa/AC-2.console.txt", out)
        self.assertIn("`AC-2.console.txt` (missing)", self.out.read_text())

    def test_leaks_in_the_body_are_named(self):
        (self.task / "qa-r2.md").write_text(REPORT.replace("Observed: 4 passed.", "Observed: 4 passed in WO-02."))
        code, out = self.render()
        self.assertEqual(code, 3)
        self.assertIn("LEAKS: 1", out)
        self.assertIn("LEAK: body: **Observed:** 4 passed in WO-02", out)

    def test_a_long_body_drops_the_excerpts(self):
        argv = ["render", "--repo", str(self.repo), "--task", str(self.task), "--report", str(self.task / "qa-r2.md"),
                "--out", str(self.out)]
        with mock.patch.object(tempo_evidence, "BODY_LIMIT", 1200), redirect_stdout(io.StringIO()):
            self.assertEqual(tempo_evidence.main(argv), 0)
        body = self.out.read_text()
        self.assertNotIn("<details><summary><code>AC-1", body)
        self.assertIn("- `AC-1.http.txt` (excerpt left out", body)
        self.assertLessEqual(len(body), 1200 + 200)

    def test_pushed_head_must_have_the_qa_tree(self):
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "a.txt").write_text("1")
        subprocess.run(git + ["add", "a.txt"], check=True)
        subprocess.run(git + ["commit", "-qm", "one"], check=True)
        qa_head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        subprocess.run(git + ["commit", "-q", "--amend", "-m", "one, folded"], check=True)  # FOLD: same tree
        folded = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        (self.task / "qa-r2.md").write_text(REPORT.replace("0123456789abcdef0123", qa_head))
        code, out = self.render("--head", folded)
        self.assertEqual(code, 0, out)
        self.assertIn(f"(the pushed `{folded[:10]}` has the same tree)", self.out.read_text())
        (self.repo / "a.txt").write_text("2")
        subprocess.run(git + ["commit", "-qam", "two"], check=True)
        moved = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        code, out = self.render("--head", moved)
        self.assertEqual(code, 2, out)
        self.assertIn("with another tree: QA again first", out)
        (self.task / "qa-r2.md").write_text(REPORT.replace("- Branch: feat/PD-9-login at 0123456789abcdef0123 (tree fedcba9876543210)", "- Branch: NIL"))
        code, out = self.render("--head", moved)
        self.assertEqual(code, 2, out)
        self.assertIn("the pushed head cannot be checked", out)

    def test_a_chain_of_stamp_only_moves_keeps_the_qa_pass_and_says_so(self):
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

        def commit(text, *extra):
            (self.repo / "a.txt").write_text(text)
            subprocess.run(git + ["add", "a.txt"], check=True)
            subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", text, *extra], check=True)
            return subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

        qa_head = commit("1")
        reworded = commit("1")  # the same tree as the QA head: the first FROM of a chain
        first = commit("2")
        again = commit("2")  # the same tree as `first`: the next FROM
        pushed = commit("3")
        (self.task / "qa-r2.md").write_text(REPORT.replace("0123456789abcdef0123", qa_head))
        moves = self.task / "stamp-moves.txt"

        def refused(text):
            if text is not None:
                moves.write_text(text)
            code, out = self.render("--head", pushed)
            self.assertEqual(code, 2, out)
            self.assertIn("with another tree: QA again first", out)

        refused(None)
        refused("")
        refused(f"{reworded} {first}\n")  # stops short of the pushed head
        refused(f"{again} {pushed}\n")  # does not start at the QA head
        refused(f"{reworded} {first}\n{pushed} {pushed}\n")  # a gap in the middle
        refused(f"{reworded} {'f' * 40}\nnot-a-line\n")  # a head git does not know
        refused(f"{'f' * 40} {pushed}\n")
        moves.write_text(f"{reworded} {first}\n\n{again} {pushed}\n")
        code, out = self.render("--head", pushed)
        self.assertEqual(code, 0, out)
        body = self.out.read_text()
        self.assertTrue(body.endswith(
            "\n---\n\nThe branch was updated onto its base after QA, and the update touched no criterion: the pushed "
            f"`{pushed[:10]}` was not retested; QA checked `{qa_head[:10]}`.\n"), body)

    def test_a_doc_only_move_keeps_the_qa_pass_and_says_so(self):
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "a.txt").write_text("1")
        subprocess.run(git + ["add", "a.txt"], check=True)
        subprocess.run(git + ["commit", "-qm", "one"], check=True)
        qa_head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "api.md").write_text("# API\n")
        subprocess.run(git + ["add", "docs"], check=True)
        subprocess.run(git + ["commit", "-qm", "docs"], check=True)
        moved = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        (self.task / "qa-r2.md").write_text(REPORT.replace("0123456789abcdef0123", qa_head))
        code, out = self.render("--head", moved)
        self.assertEqual(code, 2, out)   # without the flag, another tree is QA again
        code, out = self.render("--head", moved, "--doc-only-move")
        self.assertEqual(code, 0, out)
        body = self.out.read_text()
        self.assertIn(f"Checked on `{qa_head[:10]}`", body)
        self.assertTrue(body.endswith(f"\n---\n\nOnly docs changed after QA: the pushed `{moved[:10]}` differs from "
                                      f"`{qa_head[:10]}` in docs alone.\n"))
        with mock.patch.object(tempo_evidence, "BODY_LIMIT", 600), redirect_stdout(io.StringIO()):   # kept past the cut
            self.assertEqual(tempo_evidence.main(["render", "--repo", str(self.repo), "--task", str(self.task),
                                                  "--report", str(self.task / "qa-r2.md"), "--out", str(self.out),
                                                  "--head", moved, "--doc-only-move"]), 0)
        self.assertIn("Only docs changed after QA", self.out.read_text())
        labels = self.task / "qa" / "labels-pt-BR.json"
        labels.write_text(json.dumps({"doc_only_move": "Só docs mudaram após o QA: {pushed} difere de {head}."}),
                          encoding="utf-8")
        code, out = self.render("--head", moved, "--doc-only-move", "--labels", str(labels))
        self.assertEqual(code, 0, out)
        self.assertIn(f"Só docs mudaram após o QA: `{moved[:10]}` difere de `{qa_head[:10]}`.", self.out.read_text())
        code, out = self.render("--head", "f" * 40, "--doc-only-move")   # a head git does not know is still refused
        self.assertEqual(code, 2, out)
        self.assertIn("with another tree: QA again first", out)


class Labels(Base):
    PT = {"heading": "{title}: PASS, {passed} de {total} critérios (rodada {round})",
          "checked": "Verificado em {head}{of_branch}, no produto em execução.",
          "of_branch": " de {branch}", "steps": "Passos", "observed": "Observado", "evidence": "Evidência",
          "supporting": "Teste de apoio", "regression": "Regressão"}

    def labels(self, data):
        path = self.task / "qa" / "labels-pt-BR.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def test_labels_prints_the_english_words_render_uses(self):
        code, out = self.run_script("labels")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), tempo_evidence.LABELS_EN)

    def test_translated_labels_replace_the_fixed_words(self):
        code, out = self.render("--labels", self.labels(self.PT))
        self.assertEqual(code, 0, out)
        body = self.out.read_text(encoding="utf-8")
        self.assertIn("## QA: PASS, 3 de 3 critérios (rodada 2)", body)
        self.assertIn("Verificado em `0123456789` de `feat/PD-9-login`, no produto em execução.", body)
        for word in ("**Passos:**", "**Observado:**", "Teste de apoio: login.test.ts", "### Regressão"):
            self.assertIn(word, body)
        for word in ("**Steps:**", "**Observed:**", "Supporting test:", "### Regression", "criteria (round"):
            self.assertNotIn(word, body)
        self.assertIn("<summary>Environment</summary>", body)   # a key the file leaves out stays English
        self.assertIn("PASS", body)
        self.assertIn("AC-1", body)

    def test_no_labels_is_the_english_body(self):
        self.render()
        english = self.out.read_text()
        self.render("--labels", self.labels({}))
        self.assertEqual(self.out.read_text(), english)

    def test_bad_labels_write_nothing(self):
        cases = [({"title": "x"}, "unknown label 'title'"),
                 ({"heading": "{title}: PASS (rodada {round})"}, "must keep the placeholders"),
                 ({"steps": "Passos {x}"}, "must keep the placeholders"),
                 ({"checked": "Em {head}{of_branch} }"}, "brace that is not a plain"),
                 ({"heading": "{title.foo} {passed} {total} {round}"}, "brace that is not a plain"),
                 ({"by": "por {who!r}"}, "brace that is not a plain"),
                 ({"heading": "{{title}}: PASS {passed} {total} {round}"}, "must keep the placeholders"),
                 ({"heading": "{title} {passed} {total} {round} {round}"}, "must keep the placeholders"),
                 ({"steps": ""}, "non-empty string"),
                 (["Passos"], "one JSON object")]
        for data, want in cases:
            code, out = self.render("--labels", self.labels(data))
            self.assertEqual(code, 2, out)
            self.assertIn(want, out)
            self.assertFalse(self.out.exists())


class Post(Base):
    def post(self, body=None):
        return self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(body or self.out))

    def stored(self):
        """The comment as GitHub keeps it."""
        return json.loads((self.stub / "comment.json").read_text())["body"]

    def assert_inline(self, source):
        """Every screenshot shows where the body put it, and nothing is appended after the body."""
        shown = self.stored()
        self.assertNotIn("](AC-2.png)", shown)
        self.assertNotIn("](design/AC-2-F-1-side.png)", shown)
        self.assertEqual(shown.count("user-attachments"), 2, shown)
        self.assertIn("![AC-2 AC-2.png](https://github.com/user-attachments/assets/0)", shown)
        self.assertIn("![AC-2 design/AC-2-F-1-side.png](https://github.com/user-attachments/assets/1)", shown)
        self.assertEqual(shown.rstrip().rsplit("\n", 1)[-1], source.rstrip().rsplit("\n", 1)[-1])

    def test_attaches_what_the_body_references(self):
        self.render()
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("POSTED: https://github.com/o/r/pull/7#issuecomment-1  ATTACHED: 2", out)
        self.assertNotIn("FIXED", out)
        sent = self.posted()
        # run in the body's folder, everything named from there, so both sides of gh's match share one directory
        self.assertEqual(os.path.realpath(sent["cwd"]), os.path.realpath(self.task / "qa"))
        self.assertEqual(sent["attach"], ["AC-2.png", os.path.join("design", "AC-2-F-1-side.png")])
        self.assertEqual(sent["body"], self.out.read_text())  # gh rewrites the references itself
        self.assert_inline(sent["body"])
        calls = (self.stub / "calls.txt").read_text()
        self.assertIn("pr comment 7 -R https://github.com/o/r --body-file pr-comment-r2.md --attach AC-2.png", calls)
        self.assertNotIn("PATCH", calls)
        self.assertNotIn("git", calls.replace("github", ""))

    def test_gh_2_100_rewrites_the_references_too(self):
        # 2.100 resolved a reference from its working directory only; run in --repo it matched none (#151)
        self.render()
        (self.stub / "oldgh").write_text("1")
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertNotIn("FIXED", out)
        self.assert_inline(self.posted()["body"])
        self.assertNotIn("PATCH", (self.stub / "calls.txt").read_text())

    def test_references_gh_left_local_are_moved_to_their_uploads(self):
        self.render()
        (self.stub / "norewrite").write_text("1")
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("POSTED: https://github.com/o/r/pull/7#issuecomment-1  ATTACHED: 2", out)
        self.assertIn("FIXED: 2 screenshots", out)
        self.assert_inline(self.posted()["body"])
        want = self.out.read_text().replace("(AC-2.png)", "(https://github.com/user-attachments/assets/0)") \
            .replace("(design/AC-2-F-1-side.png)", "(https://github.com/user-attachments/assets/1)")
        self.assertEqual(self.stored(), want)   # the body as rendered, byte for byte, blank lines in excerpts kept
        self.assertIn("PATCH", (self.stub / "calls.txt").read_text())
        self.assertEqual(sorted(p.name for p in (self.task / "qa").iterdir() if p.name.startswith(".")), [])

    def test_a_reference_quoted_in_an_excerpt_is_text(self):
        self.qa("AC-3.txt", "the notes say ![AC-2](AC-2.png) and `![x](design/AC-2-F-1-side.png)`\n")
        self.cite("AC-3.txt")
        self.render()
        for mode in ("new", "norewrite"):
            (self.stub / mode).write_text("1")
            code, out = self.post()
            self.assertEqual(code, 0, out)
            self.assertIn("ATTACHED: 2", out)
            self.assertNotIn("FIXED", out) if mode == "new" else self.assertIn("FIXED: 2 screenshots", out)
            shown = self.stored()
            self.assertEqual(shown.count("user-attachments"), 2, shown)
            self.assertIn("![AC-2 AC-2.png](https://github.com/user-attachments/assets/0)", shown)
            self.assertIn("![AC-2 design/AC-2-F-1-side.png](https://github.com/user-attachments/assets/1)", shown)
            self.assertIn("`![x](design/AC-2-F-1-side.png)`", shown)
            self.assertIn("the notes say ![AC-2](AC-2.png)", self.stored())   # the excerpt as written
            self.assertEqual(self.stored().count("](AC-2.png)"), 1)

    def test_uploads_that_cannot_be_matched_are_an_error(self):
        self.render()
        (self.stub / "noappend").write_text("1")
        code, out = self.post()
        self.assertEqual(code, 2, out)
        self.assertIn("ERROR: gh left 2 screenshot references local in https://github.com/o/r/pull/7#issuecomment-1", out)
        self.assertNotIn("POSTED", out)

    def test_a_failed_update_is_an_error_and_a_resume_fixes_it(self):
        self.render()
        (self.stub / "norewrite").write_text("1")
        (self.stub / "patch.err").write_text("1")
        code, out = self.post()
        self.assertEqual(code, 2, out)
        self.assertIn("updating the comment failed: gh: Forbidden", out)
        (self.stub / "patch.err").unlink()
        (self.stub / "comments.json").write_text(json.dumps(
            [{"body": self.stored(), "html_url": "https://github.com/o/r/pull/7#issuecomment-1"}]))
        (self.stub / "post.json").unlink()
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("POSTED: already https://github.com/o/r/pull/7#issuecomment-1", out)
        self.assertIn("FIXED: 2 screenshots", out)
        self.assertFalse((self.stub / "post.json").exists())   # not posted twice
        self.assert_inline(self.out.read_text())

    def test_a_video_left_local_becomes_a_player(self):
        (self.task / "qa" / "AC-3.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
        self.cite("AC-3.mp4")
        self.render()
        (self.stub / "norewrite").write_text("1")
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("FIXED: 3 screenshots", out)
        shown = self.stored()
        self.assertIn("\nhttps://github.com/user-attachments/assets/2\n", shown)
        self.assertNotIn("AC-3.mp4", shown)

    def test_a_symlinked_folder_keeps_its_spelling(self):
        link = self.tmp / "link"
        link.symlink_to(self.repo)
        task = link / ".tempo" / "T-004"
        out = task / "qa" / "pr-comment-r2.md"
        code, msg = self.run_script("render", "--repo", str(link), "--task", str(task), "--report", str(task / "qa-r2.md"),
                                    "--out", str(out))
        self.assertEqual(code, 0, msg)
        for mode in ("new", "oldgh"):
            (self.stub / mode).write_text("1")
            code, msg = self.post(out)
            self.assertEqual(code, 0, msg)
            self.assertNotIn("FIXED", msg)
            self.assertEqual(self.posted()["attach"][0], "AC-2.png")
            self.assertNotIn("](AC-2.png)", self.stored())

    def test_a_relative_body_from_another_folder(self):
        self.render()
        rel = os.path.relpath(self.out, self.tmp)
        r = subprocess.run([sys.executable, str(SCRIPT), "post", "--repo", str(self.repo), "--pr", "7", "--body", rel],
                           capture_output=True, text=True, env=self.env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("--body-file pr-comment-r2.md --attach AC-2.png", (self.stub / "calls.txt").read_text())
        self.assertNotIn("](AC-2.png)", self.stored())

    def test_a_body_outside_qa_is_refused(self):
        code, out = self.run_script("render", "--repo", str(self.repo), "--task", str(self.task),
                                    "--report", str(self.task / "qa-r2.md"), "--out", str(self.tmp / "comment.md"))
        self.assertEqual(code, 2, out)
        self.assertIn("--out must be in", out)

    def test_alt_text_and_missing_files_are_checked(self):
        self.render()
        body = self.out.read_text()
        self.out.write_text(body.replace("![AC-2 AC-2.png](AC-2.png)", "![AC-2 for T-004](AC-2.png)"))
        code, out = self.post()
        self.assertEqual(code, 3, out)
        self.assertIn("for T-004", out)
        self.out.write_text(body.replace("(AC-2.png)", "(gone/WO-02.png)"))
        code, out = self.post()
        self.assertEqual(code, 3, out)
        self.assertIn("WO-02", out)
        self.out.write_text(body)
        (self.task / "qa" / "AC-2.png").rename(self.task / "qa" / "moved.png")   # QA moved the round
        code, out = self.post()
        self.assertEqual(code, 2, out)
        self.assertIn("references AC-2.png, which is not there", out)
        self.assertFalse((self.stub / "post.json").exists())

    def test_posts_once(self):
        self.render()
        self.post()
        posted = self.posted()["body"]
        (self.stub / "post.json").unlink()
        (self.stub / "comments.json").write_text(json.dumps([{"body": "other", "html_url": "https://x/c/0"},
                                                             {"body": posted, "html_url": "https://github.com/o/r/pull/7#issuecomment-1"}]))
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("POSTED: already https://github.com/o/r/pull/7#issuecomment-1", out)
        self.assertNotIn("FIXED", out)
        self.assertFalse((self.stub / "post.json").exists())
        self.assertIn("--paginate", (self.stub / "calls.txt").read_text())

    def test_a_gh_without_attach_names_the_screenshots(self):
        self.render()
        (self.stub / "noattach").write_text("1")
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("ATTACHED: 0", out)
        sent = self.posted()
        self.assertEqual(sent["attach"], [])
        self.assertIn("- `AC-2.png` (not attached: this gh cannot attach files)", sent["body"])
        self.assertNotIn("![", sent["body"])

    def test_refuses_a_leak(self):
        self.out.write_text("<!-- qa-evidence 0 -->\nsee .tempo/T-004/qa-r2.md\n")
        code, out = self.post()
        self.assertEqual(code, 3)
        self.assertIn("LEAK:", out)
        self.assertFalse((self.stub / "post.json").exists())

    def earlier(self, *bodies):
        """The PR's comments before this post, numbered 0, then -1, -2 ... (all older than comment 1, the new one)."""
        (self.stub / "comments.json").write_text(json.dumps(
            [{"body": b, "html_url": f"https://github.com/o/r/pull/7#issuecomment-{i - len(bodies) + 1}"}
             for i, b in enumerate(bodies)]))

    def hidden(self):
        p = self.stub / "hidden.txt"
        return p.read_text().split() if p.exists() else []

    def rounds(self, *extra, report="qa-r2.md"):
        self.render(*extra, report=report)
        return self.out.read_text()

    def test_earlier_rounds_of_the_task_are_hidden(self):
        (self.task / "qa-r1.md").write_text(REPORT.replace("T-004 / R2", "T-004 / R1"))
        first = self.rounds(report="qa-r1.md")
        now = self.rounds()
        self.assertEqual(now.splitlines()[1], first.splitlines()[1])   # one series
        self.assertNotEqual(now.splitlines()[0], first.splitlines()[0])   # two rounds
        series = first.splitlines()[1]
        others = ["pasted\u2028text\u2029with\u0085separators", "a person's comment", "> " + first, "<!-- agent-reply -->\n" + series,
                  first.replace(series, "<!-- qa-series 0000000000000000 -->"),
                  first.replace(series + "\n", "")]   # posted before the series line existed
        self.earlier(*others, first.replace("\n", "\r\n"), first)
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("HIDDEN: 2 earlier QA comment(s)", out)
        self.assertEqual(self.hidden(), ["IC_-1", "IC_0"])

    def test_a_resume_hides_what_the_lost_session_did_not_and_nothing_newer(self):
        now = self.rounds()
        series = now.splitlines()[1]
        old = f"<!-- qa-evidence 00 -->\n{series}\nold"
        (self.stub / "comments.json").write_text(json.dumps(
            [{"body": old, "html_url": "https://github.com/o/r/pull/7#issuecomment-3"},
             {"body": now, "html_url": "https://github.com/o/r/pull/7#issuecomment-1"},
             {"body": old, "html_url": "https://github.com/o/r/pull/7#issuecomment-0"}]))
        (self.stub / "comment.json").write_text(json.dumps({"body": "x"}))
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertIn("POSTED: already", out)
        self.assertEqual(self.hidden(), ["IC_0"])

    def test_a_hide_that_fails_is_a_warning(self):
        now = self.rounds()
        self.earlier(f"<!-- qa-evidence 00 -->\n{now.splitlines()[1]}\nold")
        for flag, why in (("graphql.err", "HTTP 403"), ("series.err", "HTTP 502")):
            (self.stub / flag).write_text("1")
            code, out = self.post()
            self.assertEqual(code, 0, out)
            self.assertIn("POSTED:", out)
            self.assertRegex(out, f"WARN: .*not hidden: .*{why}")
            self.assertNotIn("HIDDEN", out)
            (self.stub / flag).unlink()

    def test_a_standalone_report_hides_nothing(self):
        owned = self.rounds()
        body = self.rounds("--standalone")
        self.assertNotIn("qa-series", body)
        (self.stub / "comments.json").write_text(json.dumps(
            [{"body": owned, "html_url": "https://github.com/o/r/pull/7#issuecomment-0"}]))
        code, out = self.post()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.hidden(), [])
        self.assertNotIn("graphql", (self.stub / "calls.txt").read_text())

    def test_comments_unreadable_posts_nothing(self):
        self.render()
        (self.stub / "comments.err").write_text("1")
        code, out = self.post()
        self.assertEqual(code, 2)
        self.assertIn("ERROR: cannot read the PR's comments", out)
        self.assertFalse((self.stub / "post.json").exists())


class Units(unittest.TestCase):
    def test_a_series_is_one_task_branch_and_kind(self):
        s = tempo_evidence.series
        self.assertEqual(s("T-004", "feat/a", False), s("T-004", "feat/a", False))
        self.assertEqual(len({s("T-004", "feat/a", False), s("T-005", "feat/a", False), s("T-004", "feat/b", False),
                              s("T-004", "feat/a", True)}), 4)

    def test_marker_keys_a_standalone_report_by_its_qa_id(self):
        rep = {"round": 1, "head": "abc1234def"}
        m = tempo_evidence.marker
        self.assertEqual(m(rep, "feat/x", False), m(rep, "feat/x", False))
        self.assertEqual(m(rep, "feat/x", False, "QA-AV-12"), m(rep, "feat/x", False, "QA-AV-12"))
        self.assertEqual(len({m(rep, "feat/x", False), m(rep, "feat/x", True), m(rep, "feat/x", False, "QA-AV-12"),
                              m(rep, "feat/x", False, "QA-AV-12-2")}), 4)

    def test_qa_and_inv_ids_are_leaks(self):
        leaks = tempo_evidence.leaks
        for text in ("QA of QA-AV-12 found AC-2 failing", "see QA-AV-12-2", "see INV-AV-12", "INV-PD-9-3 said so",
                     "see QA-215", "see INV-215-2.", "see INV-gh-7", "see qa QA-gh-7-3"):
            self.assertEqual(len(leaks(text)), 1, text)
            self.assertIn("local QA or investigation id", leaks(text)[0])
        for text in ("invoice INV-2024-001", "the QA-joint report", "ticket AV-12", "QA: PASS"):
            self.assertEqual(leaks(text), [], text)

    def test_a_step_not_built_is_a_result(self):
        # #199: a Done-when step Jorge chose not to build reaches the PR comment as NOT BUILT, not dropped.
        rep = tempo_evidence.parse_report(REPORT.replace(
            "- DW-1: PASS. By: AC-1, AC-2. Observed: sign-in works end to end",
            "- DW-1: NOT BUILT. By: Jorge's answer Q-1. Observed: no ADR file"))
        self.assertIn({"tag": "DW-1", "status": "NOT BUILT", "By": "Jorge's answer Q-1", "Observed": "no ADR file"},
                      rep["results"])

    def test_fields_keep_their_order(self):
        f = tempo_evidence.fields("Method: LIVE-API. Steps: curl x. Observed: 200. Evidence: qa/AC-1.http.txt. Supporting: NIL")
        self.assertEqual(f, {"Method": "LIVE-API", "Steps": "curl x", "Observed": "200",
                             "Evidence": "qa/AC-1.http.txt", "Supporting": "NIL"})

    def test_secret_shapes(self):
        r = tempo_evidence.redact
        cases = {
            "curl -H 'Authorization: Bearer abc.def.ghi1234'": "curl -H 'Authorization: <redacted>'",
            "https://user:pw@host/x": "https://<redacted>@host/x",
            "postgres://app:p@ss@host/db": "postgres://<redacted>@host/db",
            "API_KEY=sk-abcdefghijklmnopqrstu": "API_KEY=<redacted>",
            "ghp_abcdefghijklmnopqrstuvwxyz0123": "<redacted>",
            'password="hunter2"': "password=<redacted>",
            "DB_PASSWORD='hunter2'": "DB_PASSWORD=<redacted>",
            'password: "hunter2"': "password: <redacted>",
            "client_secret: abc123": "client_secret: <redacted>",
            "curl -u admin:hunter2 x": "curl -u <redacted> x",
            "curl -b 'sid=abc' x": "curl -b <redacted> x",
            "\tauthorization: Basic dXNlcjpwYXNz": "\tauthorization: <redacted>",
            "key AIzaSyA1234567890abcdefghijklmnopqrstuv": "key <redacted>",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----": "<redacted private key>",
            '{"headers":{"cookie":"session=s3cr3t","authorization":"Basic dXNlcjpwYXNz"}}':
                '{"headers":{"cookie":"<redacted>","authorization":"<redacted>"}}',
            "{ cookie: 'sid=abc', authorization: 'Bearer AbCdEfGhIj' }": '{ cookie: "<redacted>", authorization: "<redacted>" }',
        }
        for given, want in cases.items():
            self.assertEqual(r(given), want, given)

    def test_prose_stays(self):
        r = tempo_evidence.redact
        for text in ("a token generated for the user", "return a token containing the user id", "the Basic settings page",
                     "Password: Required", "click Token: Regenerate", "max_tokens=512", "signature: valid",
                     "the author: Ana", "git checkout -b feat/login", "git push -u origin feat/x"):
            self.assertEqual(r(text), text)

    def test_home_in_every_spelling(self):
        with mock.patch.object(Path, "home", return_value=Path("/Users/jo")):
            r = tempo_evidence.redact
            self.assertEqual(r("/Users/jo/app and /Users/joan/app"), "~/app and /Users/joan/app")
            self.assertEqual(r('{"p": "\\\\Users\\\\jo\\\\app"}'), '{"p": "~\\\\app"}')
        pat = tempo_evidence.path_pattern("C:\\Users\\jorge")
        for s in ("c:/users/jorge/x", "C:\\Users\\jorge\\x", "C:\\\\Users\\\\jorge\\\\x"):
            self.assertTrue(pat.search(s), s)

    def test_decode(self):
        d = tempo_evidence.decode
        self.assertIsNone(d(b"PK\x03\x04\x00\x01"))
        self.assertEqual(d(codecs.BOM_UTF16_LE + "hi".encode("utf-16-le")), "hi")
        self.assertIsNotNone(d(("x" * 4095 + "é").encode()))


class Sections(unittest.TestCase):
    def test_an_unnumbered_section_ends_the_numbered_one(self):
        """## Learned after §7 Docs (the QA template's optional section) is not read as more §7 bullets."""
        s = tempo_evidence.sections("# QA Report: T-1 / R1\n## 7 Docs\n- NIL\n## Learned\n- pnpm dev needs PORT\n")
        self.assertEqual(s, {7: ["NIL"]})


if __name__ == "__main__":
    unittest.main()
