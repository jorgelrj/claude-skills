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

# The stub keeps the remote in $STUB/remote.json: {"ref": tip sha or null, "commits": {sha: {tree, parents, message}},
# "trees": {sha: request}}. Every uploaded blob's bytes go to $STUB/blobs/<sha>.
# patch-fail.txt: how many ref moves to refuse as not fast forward (another task moved the branch first).
# create-race.txt: the first branch create finds it already made by another task.
# patch-err.txt: an error every ref move gets (a ruleset refusing the branch).
# comments.json: the PR's comments; comments.err: reading them fails. post.txt receives a posted body.
GH = r"""#!/usr/bin/env python3
import base64, json, os, sys, pathlib, hashlib
d, a = pathlib.Path(os.environ["STUB"]), sys.argv[1:]
with open(d / "calls.txt", "a") as f:
    f.write(" ".join(a) + "\n")
rp = d / "remote.json"
remote = json.loads(rp.read_text()) if rp.exists() else {"ref": None, "commits": {}, "trees": {}}
def save(): rp.write_text(json.dumps(remote))
def body(): return json.loads(sys.stdin.read()) if "--input" in a else {}
def sha(x): return hashlib.sha1(json.dumps(x, sort_keys=True).encode()).hexdigest()
def other(msg):
    c = sha({"other": msg, "n": len(remote["commits"])})
    remote["commits"][c] = {"tree": "t0", "parents": [remote["ref"]] if remote["ref"] else [], "message": msg}
    remote["ref"] = c
if a[:2] == ["repo", "view"]:
    print(json.dumps({"nameWithOwner": "o/r", "url": "https://github.com/o/r", "defaultBranchRef": {"name": "develop"}}))
    sys.exit(0)
if a[:2] == ["pr", "comment"]:
    (d / "post.txt").write_text(pathlib.Path(a[a.index("--body-file") + 1]).read_text())
    print("https://github.com/o/r/pull/7#issuecomment-1"); sys.exit(0)
if a[0] == "api" and "/issues/" in " ".join(a):
    if (d / "comments.err").exists():
        sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
    p = d / "comments.json"
    marker = a[a.index("--jq") + 1].split('contains("')[1].split('")')[0]
    for c in json.loads(p.read_text()) if p.exists() else []:
        if marker in c["body"]: print(c["html_url"])
    sys.exit(0)
if a[0] == "api":
    method = a[a.index("-X") + 1] if "-X" in a else "GET"
    path = [x for x in a[1:] if x.startswith("repos/")][0]
    b = body()
    if path.endswith("/git/blobs"):
        s = sha(b); (d / "blobs").mkdir(exist_ok=True); (d / "blobs" / s).write_bytes(base64.b64decode(b["content"]))
        print(json.dumps({"sha": s})); sys.exit(0)
    if "/git/ref/heads/" in path:
        if not remote["ref"]:
            sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
        print(json.dumps({"object": {"sha": remote["ref"]}})); sys.exit(0)
    if "/git/commits/" in path:
        c = remote["commits"][path.rsplit("/", 1)[1]]
        print(json.dumps({"tree": {"sha": c["tree"]}, "message": c["message"]})); sys.exit(0)
    if path.endswith("/git/trees"):
        t = sha(b); remote["trees"][t] = b; save(); print(json.dumps({"sha": t})); sys.exit(0)
    if path.endswith("/git/commits"):
        c = sha(b); remote["commits"][c] = {"tree": b["tree"], "parents": b["parents"], "message": b["message"]}; save()
        print(json.dumps({"sha": c})); sys.exit(0)
    if "/git/refs" in path:
        if (d / "patch-err.txt").exists():
            sys.stderr.write((d / "patch-err.txt").read_text()); sys.exit(1)
        cr = d / "create-race.txt"
        if method == "POST" and cr.exists():
            cr.unlink(); other("QA evidence: another task round 1"); save()
            sys.stderr.write("gh: Reference already exists (HTTP 422)\n"); sys.exit(1)
        pf = d / "patch-fail.txt"
        if method == "PATCH" and pf.exists() and int(pf.read_text()) > 0:
            pf.write_text(str(int(pf.read_text()) - 1)); other("QA evidence: another task round 1"); save()
            sys.stderr.write("gh: Update is not a fast forward (HTTP 422)\n"); sys.exit(1)
        if method == "PATCH":
            assert b["force"] is False
            assert remote["ref"] in remote["commits"][b["sha"]]["parents"], "not a fast forward"
        remote["ref"] = b["sha"]; save(); print("{}"); sys.exit(0)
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
        (self.task / "state.json").write_text(json.dumps({"task_branch": "feat/PD-9-login"}))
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

    def remote(self):
        return json.loads((self.stub / "remote.json").read_text())

    def uploaded(self):
        d = self.stub / "blobs"
        return b"\n".join(p.read_bytes() for p in d.iterdir()) if d.exists() else b""


class Render(Base):
    def test_uploads_evidence_and_writes_the_comment(self):
        code, out = self.render()
        self.assertEqual(code, 0, out)
        self.assertIn("UPLOADED: 4  LEAKS: 0", out)
        body = self.out.read_text()
        self.assertTrue(body.startswith("<!-- qa-evidence "))
        self.assertIn("## QA: PASS, 3 of 3 criteria (round 2)", body)
        self.assertIn("> WHEN a user signs in, the system shall show the dashboard with their name.", body)
        self.assertIn("> WHEN a user posts valid credentials, the system shall return a token generated for the user.", body)
        self.assertIn("> users can sign in", body)
        tip = self.remote()["ref"]
        self.assertIn(f"![AC-2 AC-2.png](https://github.com/o/r/blob/{tip}/feat/PD-9-login/r2/AC-2.png?raw=true)", body)
        self.assertIn(f"design/AC-2-F-1-side.png](https://github.com/o/r/blob/{tip}/", body)  # the + DESIGN side-by-side
        self.assertIn(f'<summary><a href="https://github.com/o/r/blob/{tip}/feat/PD-9-login/r2/AC-1.http.txt">AC-1.http.txt</a>', body)
        self.assertIn("Evidence:** run R12 TREE abc123", body)
        self.assertIn("### Regression", body)
        self.assertNotIn("T-004", body)
        commit = self.remote()["commits"][tip]
        self.assertEqual(commit["parents"], [])  # an orphan branch
        self.assertTrue(commit["message"].startswith("QA evidence: feat/PD-9-login round 2"))
        paths = sorted(e["path"] for e in self.remote()["trees"][commit["tree"]]["tree"])
        self.assertEqual(paths, ["feat/PD-9-login/r2/AC-1.http.txt", "feat/PD-9-login/r2/AC-2.console.txt",
                                 "feat/PD-9-login/r2/AC-2.png", "feat/PD-9-login/r2/design/AC-2-F-1-side.png"])

    def test_secrets_and_home_never_leave(self):
        self.render()
        body = self.out.read_text()
        uploaded = self.uploaded().decode("utf-8", "replace")
        for secret in SECRETS + (str(Path.home()),):
            self.assertNotIn(secret, body)
            self.assertNotIn(secret, uploaded)  # the uploaded copies, not only the excerpts
        self.assertIn("Authorization: <redacted>", body)
        self.assertIn("  Cookie: <redacted>", body)
        self.assertIn('"token": "<redacted>"', body)
        self.assertIn("~/Projects/app", body)
        self.assertIn("Chromium 131", body)

    def test_mentions_and_issue_links_are_quiet(self):
        self.render()
        body = self.out.read_text()
        self.assertIn("as @\u200badmin", body)
        self.assertIn("as #\u200b12 asked", body)
        self.assertIn("postgres://<redacted>@localhost/db", body)  # not a mention

    def test_a_leak_in_a_file_uploads_nothing(self):
        self.qa("AC-3.txt", "\n".join(f"line {n}" for n in range(60)) + "\nsee WO-02 for the fixture\n")  # past the excerpt
        self.cite("AC-3.txt")
        code, out = self.render()
        self.assertEqual(code, 3, out)
        self.assertIn("LEAK: qa/AC-3.txt: see WO-02 for the fixture", out)
        self.assertFalse((self.stub / "remote.json").exists())
        self.assertFalse((self.stub / "blobs").exists())
        self.assertFalse(self.out.exists())

    def test_local_paths_become_names(self):
        wt = self.repo / ".tempo" / "worktrees" / "T-004-int"
        self.qa("AC-3.txt", f"rootdir: {wt}/app\nconfig {self.repo}/pytest.ini\ncache /tmp/x/.tempo/cache/T-004/y\n")
        self.cite("AC-3.txt")
        code, out = self.render("--worktree-root", ".tempo/worktrees")
        self.assertEqual(code, 0, out)
        text = self.uploaded().decode("utf-8", "replace")
        self.assertIn("rootdir: <worktree>/app", text)
        self.assertIn("config <repo>/pytest.ini", text)
        self.assertIn("cache <local path>", text)
        self.assertNotIn("T-004", text)

    def test_text_cut_at_4096_and_utf16_are_redacted(self):
        har = "x" * 4095 + "é" + '\n{"name": "Cookie", "value": "sid=SESSIONSECRET"}\nAuthorization: Bearer SECRETTOKEN123456\n'
        (self.task / "qa" / "AC-3.har").write_text(har, encoding="utf-8")
        (self.task / "qa" / "AC-3.ps.txt").write_bytes(codecs.BOM_UTF16_LE + "Authorization: Bearer PSTOKEN1234567\n".encode("utf-16-le"))
        self.cite("AC-3.har", "AC-3.ps.txt")
        code, out = self.render()
        self.assertEqual(code, 0, out)
        text = self.uploaded().decode("utf-8", "replace")
        for secret in ("SESSIONSECRET", "SECRETTOKEN123456", "PSTOKEN1234567"):
            self.assertNotIn(secret, text)
        self.assertIn('"value": "<redacted>"', text)

    def test_binary_files_are_not_uploaded(self):
        (self.task / "qa" / "AC-3.zip").write_bytes(b"PK\x03\x04\x00\x00Authorization: Bearer ZIPTOKEN12345")
        self.cite("AC-3.zip")
        code, out = self.render()
        self.assertEqual(code, 0, out)
        self.assertIn("SKIPPED: qa/AC-3.zip (binary", out)
        self.assertNotIn(b"ZIPTOKEN", self.uploaded())
        self.assertIn("`AC-3.zip` (kept local: binary, cannot be redacted)", self.out.read_text())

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
        self.assertIn("/feat/PD-9-web-joint/r1/AC-2.png", body)

    def test_next_upload_goes_on_top_of_the_branch(self):
        self.render()
        first = self.remote()["ref"]
        (self.stub / "patch-fail.txt").write_text("1")  # another task moves the branch once
        code, out = self.render()
        self.assertEqual(code, 0, out)
        tip = self.remote()["ref"]
        self.assertNotEqual(tip, first)
        self.assertNotEqual(self.remote()["commits"][tip]["parents"], [first])  # made again on the moved tip
        self.assertIn(f"/blob/{tip}/", self.out.read_text())

    def test_a_branch_made_by_another_task_first(self):
        (self.stub / "create-race.txt").write_text("1")
        code, out = self.render()
        self.assertEqual(code, 0, out)
        tip = self.remote()["ref"]
        self.assertEqual(len(self.remote()["commits"][tip]["parents"]), 1)  # on top of the other task's commit

    def test_code_branches_are_refused(self):
        for name in ("develop", "main", "feat/PD-9-login"):  # the default branch, a base, the task branch
            code, out = self.render("--branch", name)
            self.assertEqual(code, 2, out)
            self.assertIn("it holds code", out)
        # an existing branch whose tip is not an evidence commit (gh-pages, a code branch)
        (self.stub / "remote.json").write_text(json.dumps(
            {"ref": "c1", "commits": {"c1": {"tree": "t", "parents": [], "message": "Add docs"}}, "trees": {}}))
        code, out = self.render("--branch", "gh-pages")
        self.assertEqual(code, 2, out)
        self.assertIn("not a QA evidence commit", out)
        self.assertEqual(self.remote()["ref"], "c1")
        code, out = self.render("--branch", "tempo/evidence")
        self.assertEqual(code, 2)
        self.assertIn("cannot be under tempo/", out)

    def test_other_ref_errors_are_not_retried(self):
        (self.stub / "patch-err.txt").write_text("gh: Repository rule violations found (HTTP 422)\n")
        code, out = self.render()
        self.assertEqual(code, 2, out)
        self.assertIn("ERROR: cannot move qa-evidence: gh: Repository rule violations", out)
        self.assertEqual((self.stub / "calls.txt").read_text().count("/git/refs"), 1)

    def test_a_fail_report_is_not_posted(self):
        (self.task / "qa-r2.md").write_text(REPORT.replace("## 6 Result\nPASS.", "## 6 Result\nFAIL."))
        code, out = self.render()
        self.assertEqual(code, 2)
        self.assertIn("ERROR: qa-r2.md is FAIL", out)
        self.assertFalse(self.out.exists())

    def test_missing_file_and_dry_run(self):
        (self.task / "qa" / "AC-2.console.txt").unlink()
        code, out = self.render("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("UPLOADED: 0", out)
        self.assertIn("MISSING: qa/AC-2.console.txt", out)
        self.assertFalse((self.stub / "remote.json").exists())
        body = self.out.read_text()
        self.assertIn("Screenshot `AC-2.png` (not uploaded)", body)
        self.assertIn("`AC-2.console.txt` (missing)", body)

    def test_no_branch_uploads_nothing(self):
        code, out = self.render("--branch", "")
        self.assertEqual(code, 0, out)
        self.assertIn("UPLOADED: 0", out)
        self.assertFalse((self.stub / "remote.json").exists())
        self.assertIn("<code>AC-1.http.txt</code>", self.out.read_text())  # the excerpt still shows

    def test_leaks_in_the_body_are_named(self):
        (self.task / "qa-r2.md").write_text(REPORT.replace("Observed: 4 passed.", "Observed: 4 passed in WO-02."))
        code, out = self.render("--dry-run")
        self.assertEqual(code, 3)
        self.assertIn("LEAKS: 1", out)
        self.assertIn("LEAK: body: **Observed:** 4 passed in WO-02", out)

    def test_a_long_body_drops_the_excerpts(self):
        argv = ["render", "--repo", str(self.repo), "--task", str(self.task), "--report", str(self.task / "qa-r2.md"),
                "--out", str(self.out), "--dry-run"]
        with mock.patch.object(tempo_evidence, "BODY_LIMIT", 1200), redirect_stdout(io.StringIO()):
            self.assertEqual(tempo_evidence.main(argv), 0)
        body = self.out.read_text()
        self.assertNotIn("<details><summary><code>AC-1", body)
        self.assertIn("- `AC-1.http.txt`", body)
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
        code, out = self.render("--head", folded, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn(f"(the pushed `{folded[:10]}` has the same tree)", self.out.read_text())
        (self.repo / "a.txt").write_text("2")
        subprocess.run(git + ["commit", "-qam", "two"], check=True)
        moved = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        code, out = self.render("--head", moved, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("with another tree: QA again first", out)
        (self.task / "qa-r2.md").write_text(REPORT.replace("- Branch: feat/PD-9-login at 0123456789abcdef0123 (tree fedcba9876543210)", "- Branch: NIL"))
        code, out = self.render("--head", moved, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("the pushed head cannot be checked", out)


class Post(Base):
    def test_posts_once(self):
        self.render()
        code, out = self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(self.out))
        self.assertEqual(code, 0, out)
        self.assertIn("POSTED: https://github.com/o/r/pull/7#issuecomment-1", out)
        posted = (self.stub / "post.txt").read_text()
        (self.stub / "post.txt").unlink()
        (self.stub / "comments.json").write_text(json.dumps([{"body": "other", "html_url": "https://x/c/0"},
                                                             {"body": posted, "html_url": "https://x/c/1"}]))
        code, out = self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(self.out))
        self.assertEqual(code, 0)
        self.assertIn("POSTED: already https://x/c/1", out)
        self.assertFalse((self.stub / "post.txt").exists())
        self.assertIn("--paginate", (self.stub / "calls.txt").read_text())

    def test_refuses_a_leak(self):
        self.out.write_text("<!-- qa-evidence 0 -->\nsee .tempo/T-004/qa-r2.md\n")
        code, out = self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(self.out))
        self.assertEqual(code, 3)
        self.assertIn("LEAK:", out)
        self.assertFalse((self.stub / "post.txt").exists())

    def test_comments_unreadable_posts_nothing(self):
        self.render()
        (self.stub / "comments.err").write_text("1")
        code, out = self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(self.out))
        self.assertEqual(code, 2)
        self.assertIn("ERROR: cannot read the PR's comments", out)
        self.assertFalse((self.stub / "post.txt").exists())


class Units(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
