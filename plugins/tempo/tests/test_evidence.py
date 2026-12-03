"""Tests for tempo_evidence.py (QA evidence posted to the PR) against a stub gh that plays the git data API.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
SCRIPT = SCRIPTS / "tempo_evidence.py"
sys.path.insert(0, str(SCRIPTS))
import tempo_evidence  # noqa: E402

# The stub keeps the remote in $STUB/remote.json: {"ref": tip sha or null, "commits": {sha: {"tree", "parents"}}}.
# patch-fail.txt holds how many ref moves to refuse as not fast forward (another task moved the branch first).
# comments.json is the PR's comments; post.txt receives a posted body.
GH = r"""#!/usr/bin/env python3
import json, os, sys, pathlib, hashlib
d, a = pathlib.Path(os.environ["STUB"]), sys.argv[1:]
with open(d / "calls.txt", "a") as f:
    f.write(" ".join(a) + "\n")
rp = d / "remote.json"
remote = json.loads(rp.read_text()) if rp.exists() else {"ref": None, "commits": {}, "trees": {}}
def save(): rp.write_text(json.dumps(remote))
def body(): return json.loads(sys.stdin.read()) if "--input" in a else {}
def sha(x): return hashlib.sha1(json.dumps(x, sort_keys=True).encode()).hexdigest()
if a[:2] == ["repo", "view"]:
    print(json.dumps({"nameWithOwner": "o/r", "url": "https://github.com/o/r"})); sys.exit(0)
if a[:2] == ["pr", "view"]:
    p = d / "comments.json"
    print(json.dumps({"comments": json.loads(p.read_text()) if p.exists() else []})); sys.exit(0)
if a[:2] == ["pr", "comment"]:
    (d / "post.txt").write_text(pathlib.Path(a[a.index("--body-file") + 1]).read_text())
    print("https://github.com/o/r/pull/7#issuecomment-1"); sys.exit(0)
if a[0] == "api":
    method = a[a.index("-X") + 1] if "-X" in a else "GET"
    path = [x for x in a[1:] if x.startswith("repos/")][0]
    b = body()
    if path.endswith("/git/blobs"):
        print(json.dumps({"sha": sha(b)})); sys.exit(0)
    if "/git/ref/heads/" in path:
        if not remote["ref"]:
            sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
        print(json.dumps({"object": {"sha": remote["ref"]}})); sys.exit(0)
    if "/git/commits/" in path:
        print(json.dumps({"tree": {"sha": remote["commits"][path.rsplit("/", 1)[1]]["tree"]}})); sys.exit(0)
    if path.endswith("/git/trees"):
        t = sha(b); remote["trees"][t] = b; save(); print(json.dumps({"sha": t})); sys.exit(0)
    if path.endswith("/git/commits"):
        c = sha(b); remote["commits"][c] = {"tree": b["tree"], "parents": b["parents"]}; save()
        print(json.dumps({"sha": c})); sys.exit(0)
    if "/git/refs" in path:
        pf = d / "patch-fail.txt"
        if method == "PATCH" and pf.exists() and int(pf.read_text()) > 0:
            pf.write_text(str(int(pf.read_text()) - 1))
            other = sha({"other": pf.read_text()}); remote["commits"][other] = {"tree": "t0", "parents": [remote["ref"]]}
            remote["ref"] = other; save()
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
- AC-2: PASS. Method: LIVE-WEB + DESIGN. Steps: open /login, sign in. Observed: the dashboard shows the user's name.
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
- [AC-1] WHEN a user posts valid credentials, the system shall return 200 with a token. Test: login.test.ts. Live: API /login
- [AC-2] WHEN a user signs in, the system shall show the dashboard with their name. Test: e2e. Live: WEB /login
- [AC-3] WHEN the session module loads, the system shall behave as before. Test: unit. Live: NONE (refactor: same API)
"""
TASK = "## 4 Clarity\n- DW-1: users can sign in\n"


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
        self.task = self.tmp / "task"
        (self.task / "qa" / "design").mkdir(parents=True)
        (self.task / "state.json").write_text(json.dumps({"task_branch": "feat/PD-9-login"}))
        (self.task / "qa-r2.md").write_text(REPORT)
        (self.task / "spec.md").write_text(SPEC)
        (self.task / "task.md").write_text(TASK)
        (self.task / "qa" / "AC-1.http.txt").write_text(
            "POST /login HTTP/1.1\nAuthorization: Bearer abcdefghijklmnop\nCookie: sid=xyz\n\n"
            'HTTP/1.1 200 OK\n\n{"token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlMTIz", "name": "Ana"}\n')
        (self.task / "qa" / "AC-2.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        (self.task / "qa" / "AC-2.console.txt").write_text(f"no errors\nloaded from {Path.home()}/Projects/app\n")
        (self.task / "qa" / "design" / "AC-2-F-1-side.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 64)
        self.out = self.task / "qa" / "pr-comment-r2.md"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, *args):
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout

    def render(self, *extra):
        return self.run_script("render", "--repo", str(self.tmp), "--task", str(self.task),
                               "--report", str(self.task / "qa-r2.md"), "--criteria", str(self.task / "spec.md"),
                               "--criteria", str(self.task / "task.md"), "--out", str(self.out), *extra)

    def remote(self):
        return json.loads((self.stub / "remote.json").read_text())


class Render(Base):
    def test_uploads_evidence_and_writes_the_comment(self):
        code, out = self.render()
        self.assertEqual(code, 0, out)
        self.assertIn("UPLOADED: 4  LEAKS: 0", out)
        body = self.out.read_text()
        self.assertTrue(body.startswith("<!-- qa-evidence "))
        self.assertIn("## QA: PASS, 3 of 3 criteria (round 2)", body)
        self.assertIn("> WHEN a user signs in, the system shall show the dashboard with their name.", body)
        self.assertIn("> users can sign in", body)
        tip = self.remote()["ref"]
        self.assertIn(f"![AC-2 AC-2.png](https://github.com/o/r/blob/{tip}/feat/PD-9-login/r2/AC-2.png?raw=true)", body)
        self.assertIn(f"design/AC-2-F-1-side.png](https://github.com/o/r/blob/{tip}/", body)  # the + DESIGN side-by-side
        self.assertIn(f'<summary><a href="https://github.com/o/r/blob/{tip}/feat/PD-9-login/r2/AC-1.http.txt">AC-1.http.txt</a>', body)
        self.assertIn("Evidence:** run R12 TREE abc123", body)
        self.assertIn("### Regression", body)
        self.assertNotIn("T-004", body)
        # an orphan branch: the first commit has no parent, and the tree holds the four files
        commit = self.remote()["commits"][tip]
        self.assertEqual(commit["parents"], [])
        paths = sorted(e["path"] for e in self.remote()["trees"][commit["tree"]]["tree"])
        self.assertEqual(paths, ["feat/PD-9-login/r2/AC-1.http.txt", "feat/PD-9-login/r2/AC-2.console.txt",
                                 "feat/PD-9-login/r2/AC-2.png", "feat/PD-9-login/r2/design/AC-2-F-1-side.png"])

    def test_secrets_and_home_never_leave(self):
        self.render()
        body = self.out.read_text()
        for secret in ("abcdefghijklmnop", "sid=xyz", "eyJhbGciOiJIUzI1NiJ9", "hunter2", "Sup3rSecret", str(Path.home())):
            self.assertNotIn(secret, body)
        self.assertIn("Authorization: <redacted>", body)
        self.assertIn('"token": "<redacted>"', body)
        self.assertIn("~/Projects/app", body)
        self.assertIn("Chromium 131", body)
        # the uploaded copy is redacted too
        calls = (self.stub / "calls.txt").read_text()
        self.assertNotIn("abcdefghijklmnop", calls)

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

    def test_tempo_branch_refused(self):
        code, out = self.render("--branch", "tempo/evidence")
        self.assertEqual(code, 2)
        self.assertIn("cannot be under tempo/", out)

    def test_leaks_are_named(self):
        (self.task / "qa-r2.md").write_text(REPORT.replace("Observed: 4 passed.", "Observed: 4 passed in WO-02, see .tempo/T-004/x."))
        code, out = self.render("--dry-run")
        self.assertEqual(code, 3)
        self.assertIn("LEAKS: 1", out)
        self.assertIn("LEAK: **Observed:** 4 passed in WO-02", out)


class Post(Base):
    def test_posts_once(self):
        self.render()
        code, out = self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(self.out))
        self.assertEqual(code, 0, out)
        self.assertIn("POSTED: https://github.com/o/r/pull/7#issuecomment-1", out)
        posted = (self.stub / "post.txt").read_text()
        (self.stub / "post.txt").unlink()
        (self.stub / "comments.json").write_text(json.dumps([{"body": posted, "url": "https://x/c/1"}]))
        code, out = self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(self.out))
        self.assertEqual(code, 0)
        self.assertIn("POSTED: already https://x/c/1", out)
        self.assertFalse((self.stub / "post.txt").exists())

    def test_refuses_a_leak(self):
        self.out.write_text("<!-- qa-evidence 0 -->\nsee .tempo/T-004/qa-r2.md\n")
        code, out = self.run_script("post", "--repo", str(self.tmp), "--pr", "7", "--body", str(self.out))
        self.assertEqual(code, 3)
        self.assertIn("LEAK:", out)
        self.assertFalse((self.stub / "post.txt").exists())


class Units(unittest.TestCase):
    def test_fields_keep_their_order(self):
        f = tempo_evidence.fields("Method: LIVE-API. Steps: curl x. Observed: 200. Evidence: qa/AC-1.http.txt. Supporting: NIL")
        self.assertEqual(f, {"Method": "LIVE-API", "Steps": "curl x", "Observed": "200",
                             "Evidence": "qa/AC-1.http.txt", "Supporting": "NIL"})

    def test_redact_shapes(self):
        r = tempo_evidence.redact
        self.assertEqual(r("curl -H 'Authorization: Bearer abc.def.ghi1234'"), "curl -H 'Authorization: <redacted>'")
        self.assertEqual(r("https://user:pw@host/x"), "https://<redacted>@host/x")
        self.assertEqual(r("API_KEY=sk-abcdefghijklmnopqrstu"), "API_KEY=<redacted>")
        self.assertEqual(r("ghp_abcdefghijklmnopqrstuvwxyz0123"), "<redacted>")
        self.assertEqual(r("the author: Ana"), "the author: Ana")


if __name__ == "__main__":
    unittest.main()
