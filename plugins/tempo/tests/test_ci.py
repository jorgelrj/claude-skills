"""Tests for tempo_ci.py (the CI-WAIT watcher and evidence collector) against a stub gh.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_ci  # noqa: E402

# The stub answers from files in $STUB: pr.json, checks.json (+ checks.exit), log.txt, runs.json (runs on the head),
# log.fail (the next `run view` fails once), joblog.fail and job.fail (the next N reads of a whole job log, or of a
# job's steps, fail; N is the file's content), runs-prt.json (pull_request_target runs), review.json (the artifact of run 42), job-<id>.json (a job's steps),
# joblog.txt (a whole job log, `job<TAB>UNKNOWN STEP<TAB><timestamp> line`), rules.json (the base's rulesets),
# protection.json or protection.err (its classic protection, or gh's error for it), checks.err and view.err (every
# `pr checks` or `pr view` fails with that text), checks.fail and view.fail (the next N fail), reviews.json, review-comments.json
# (or review-comments.err), issue-comments.json (the PR's reviews and comments; a page each, or several pages back to
# back as `gh api --paginate` prints them). view.strict: `pr view --json F` answers only the fields F, as gh does.
# view-<k>.json answers the k-th `pr view` that asks for the state (a watch poll), rules-<base, / as ->.json the
# rulesets of that base; without them pr.json and rules.json answer.
GH = """#!/usr/bin/env python3
import os, sys, pathlib
d, a = pathlib.Path(os.environ["STUB"]), sys.argv[1:]
with open(d / "calls.txt", "a") as f:
    f.write(" ".join(a) + "\\n")
def out(name, code=0):
    p = d / name
    sys.stdout.write(p.read_text() if p.exists() else "")
    sys.exit(code)
def per_pr(name):  # pr-<n>.json, checks-<n>.json answer for PR n when they exist (several PRs), else the plain file
    ext = name.split(".")[0] + "-" + a[2] + "." + name.split(".")[1]
    return ext if (d / ext).exists() else name
def blip(name):  # name holds how many more reads fail
    p = d / name
    if p.exists() and int(p.read_text() or 0) > 0:
        p.write_text(str(int(p.read_text()) - 1)); sys.stderr.write("dial tcp: i/o timeout\\n"); sys.exit(1)
def err(name):  # every read fails with what name holds
    if (d / name).exists():
        sys.stderr.write((d / name).read_text()); sys.exit(1)
if a[:2] == ["pr", "view"]: blip("view.fail"); err("view.err")
if a[:2] == ["pr", "checks"]: blip("checks.fail"); err("checks.err")
def view():
    k = sum(1 for c in (d / "calls.txt").read_text().splitlines() if c.startswith("pr view ") and " state," in c)
    return "view-%d.json" % k if (d / ("view-%d.json" % k)).exists() else per_pr("pr.json")
if a[:2] == ["pr", "view"] and (d / "view.strict").exists() and "--json" in a:  # as gh: only the fields asked for
    import json; want = a[a.index("--json") + 1].split(",")
    print(json.dumps({k: v for k, v in json.loads((d / view()).read_text()).items() if k in want})); sys.exit(0)
if a[:2] == ["pr", "view"]: out(view())
if a[:2] == ["pr", "checks"]:
    x = per_pr("checks.exit") if (d / per_pr("checks.exit")).exists() else None
    out(per_pr("checks.json"), int((d / x).read_text()) if x else 0)
if a[:1] == ["api"] and "/commits/" in a[1] and a[1].endswith(("/check-runs", "/status")):
    base = a[1].split("/commits/")[1].split("/")[0]
    f = "base-" + base + ("-runs.json" if a[1].endswith("/check-runs") else "-status.json")
    if (d / "base.err").exists():
        sys.stderr.write((d / "base.err").read_text()); sys.exit(1)
    out(f)
if a[:2] == ["run", "view"] and (d / "log.fail").exists():  # one failed read (a network blip), then the log
    (d / "log.fail").unlink(); sys.stderr.write("failed to get run log: dial tcp: i/o timeout\\n"); sys.exit(1)
if a[:2] == ["run", "view"] and "--log" in a: blip("joblog.fail")
if a[:1] == ["api"] and "/actions/jobs/" in a[1]: blip("job.fail")
if a[:2] == ["run", "view"]: out("log.txt" if "--log-failed" in a else "joblog.txt")
if a[:1] == ["api"] and "/rules/branches/" in a[1]:
    if (d / "rules.err").exists():
        sys.stderr.write((d / "rules.err").read_text()); sys.exit(1)
    b = "rules-" + a[1].split("/rules/branches/")[1].replace("/", "-") + ".json"
    out(b if (d / b).exists() else "rules.json")
if a[:1] == ["api"] and a[1].endswith("/protection"):
    if (d / "protection.err").exists():
        sys.stderr.write((d / "protection.err").read_text()); sys.exit(1)
    out("protection.json")
if a[:1] == ["api"] and a[1].endswith("/reviews"): out("reviews.json")
if a[:1] == ["api"] and "/pulls/" in a[1] and a[1].endswith("/comments"):
    if (d / "review-comments.err").exists():
        sys.stderr.write((d / "review-comments.err").read_text()); sys.exit(1)
    out("review-comments.json")
if a[:1] == ["api"] and "/issues/" in a[1] and a[1].endswith("/comments"): out("issue-comments.json")
if a[:2] == ["api", "graphql"]: out("threads.json")
if a[:1] == ["api"] and "/activity?" in a[1]: out("activity.json")
if a[:1] == ["api"] and "/commits/" in a[1]: out("commit.json")
if a[:1] == ["api"]: out("job-" + a[1].rsplit("/", 1)[-1] + ".json")
if a[:2] == ["run", "list"]: out("runs-prt.json" if "--event" in a else "runs.json")
if a[:2] == ["run", "download"]:
    if a[2] != "42" or not (d / "review.json").exists():
        sys.stderr.write("no artifact matches any of the names\\n"); sys.exit(1)
    dest = pathlib.Path(a[a.index("-D") + 1]); dest.mkdir(parents=True, exist_ok=True)
    (dest / "review.json").write_text((d / "review.json").read_text()); sys.exit(0)
sys.exit(2)
"""

NONE = "  REVIEW: NIL  COMMENTS: 0  UNTIL: NIL"  # collect's summary tail when the PR has no reviews or comments
PR = {"state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": "abc123", "url": "https://x/pull/7",
      "title": "feat(PD-1): a change"}


def required_rule(*names):
    return {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": n} for n in names]}}


class Verdict(unittest.TestCase):
    def test_each_state_has_its_line(self):
        green = [{"name": "ci-gate", "bucket": "pass"}]
        self.assertIsNone(tempo_ci.verdict(PR, green))  # green but not merged: keep waiting
        self.assertIsNone(tempo_ci.verdict(PR, [{"name": "ci-gate", "bucket": "pending"}]))
        early = [{"name": "flutter", "bucket": "fail"}, {"name": "ai-review", "bucket": "pending"}]
        self.assertIsNone(tempo_ci.verdict(PR, early))  # the review still runs: wait, so one round sees both
        self.assertEqual(tempo_ci.waiting(early), "pending ai-review; red so far: flutter")
        self.assertEqual(tempo_ci.verdict({**PR, "state": "MERGED"}, []), ("MERGED", PR["url"]))
        self.assertEqual(tempo_ci.verdict({**PR, "state": "CLOSED"}, green), ("CLOSED", PR["url"]))
        self.assertEqual(tempo_ci.verdict({**PR, "mergeStateStatus": "DIRTY"}, green), ("CONFLICT", PR["url"]))
        self.assertEqual(tempo_ci.verdict({**PR, "isDraft": True}, green), ("DRAFT", PR["url"]))
        self.assertEqual(tempo_ci.verdict(PR, green + [{"name": "ai-review", "bucket": "fail"}, {"name": "web", "bucket": "cancel"}]),
                         ("RED", "ai-review, web"))
        self.assertEqual(tempo_ci.waiting([]), "pending (no checks reported yet)")
        self.assertTrue(tempo_ci.waiting(green).startswith("green"))
        # a required check that has not reported yet (a commit status posts when its run ends) counts as pending
        fast_fail = tempo_ci.with_required([{"name": "ci-gate", "bucket": "fail"}], ["ci-gate", "ai-review"])
        self.assertIsNone(tempo_ci.verdict(PR, fast_fail))
        self.assertEqual(tempo_ci.waiting(tempo_ci.with_required(green, ["ai-review"])), "pending ai-review")

    def test_ours_and_utc(self):
        self.assertTrue(tempo_ci.ours("<!-- qa-evidence 0123 -->\n## QA"))
        self.assertTrue(tempo_ci.ours("<!-- agent-reply -->\nFixed in abc."))
        self.assertTrue(tempo_ci.ours(" /code-review\n"))
        self.assertFalse(tempo_ci.ours("/code-review found:\n- a bug"))
        self.assertFalse(tempo_ci.ours("Please target master"))
        self.assertEqual(tempo_ci.utc("2026-12-15T09:00:00+01:00"), "2026-12-15T08:00:00Z")
        self.assertEqual(tempo_ci.utc("2026-12-15T08:00:00Z"), "2026-12-15T08:00:00Z")
        self.assertEqual(tempo_ci.utc(None), "")

    def test_review_findings_keeps_critical_and_high(self):
        items = [{"severity": "HIGH", "file": "a"}, {"severity": "medium"}, {"severity": "critical"}, "junk"]
        self.assertEqual(len(tempo_ci.review_findings({"findings": items})), 2)
        self.assertEqual(len(tempo_ci.review_findings(items)), 2)
        self.assertEqual(tempo_ci.review_findings({}), [])


@unittest.skipIf(os.name == "nt", "the gh stub is a script with a shebang")
class StubBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-ci-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "gh").write_text(GH)
        (self.tmp / "bin" / "gh").chmod(0o755)
        self.env = {**os.environ, "TEMPO_NOTIFY": "0", "STUB": str(self.tmp), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        self.put("pr.json", PR)

    def put(self, name, data):
        (self.tmp / name).write_text(data if isinstance(data, str) else json.dumps(data))

    def ci(self, *args, code=0):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), *map(str, args), "--pr", "7", "--repo", str(self.tmp)],
                           capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout


class Stub(StubBase):
    def test_watch_waits_on_green_and_stops_on_merge_or_red(self):
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass", "state": "SUCCESS"}])
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.3"),
                         "TIMEOUT: green (every check passed; the PR is not merged yet)\n")
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pending"}]); self.put("checks.exit", "8")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1"), "TIMEOUT: pending ci-gate\n")
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}]); self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60"), "RED: ci-gate\n")
        self.put("pr.json", {**PR, "state": "MERGED"})
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60"), f"MERGED: {PR['url']}\n")

    def put_pr824(self):
        """Issue 158 (PR 824): green checks, but two reviews request changes, sonar left inline comments and a bot
        comment says the validation failed. TEMPO's own QA comment and its /code-review are there too."""
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}, {"name": "SonarCloud", "bucket": "pass"}])
        self.put("pr.json", {**PR, "reviewDecision": "CHANGES_REQUESTED"})
        # two pages back to back, as `gh api --paginate` prints them
        self.put("reviews.json", json.dumps([
            {"user": {"login": "github-actions[bot]"}, "state": "CHANGES_REQUESTED", "submitted_at": "2026-12-14T21:20:00Z",
             "commit_id": "abc123", "body": "Code review automatizado: REPROVADO\n1 alto: BUG001 account_move_payment.py:51"}])
            + "\n" + json.dumps([
            {"user": {"login": "sonarqubecloud[bot]"}, "state": "CHANGES_REQUESTED", "submitted_at": "2026-12-14T21:25:00Z",
             "commit_id": "abc123", "body": "Changes requested. High risk, 2 findings"},
            {"user": {"login": "sonarqubecloud[bot]"}, "state": "COMMENTED", "submitted_at": "2026-12-14T21:25:01Z", "body": ""}]))
        self.put("review-comments.json", [
            {"user": {"login": "sonarqubecloud[bot]"}, "path": "migrations/18.0.2/pre.py", "line": 3,
             "updated_at": "2026-12-14T21:25:01Z", "body": "Migration version clashes with 18.0.2 on the base"},
            {"user": {"login": "sonarqubecloud[bot]"}, "path": "models/move.py", "line": None, "original_line": 40,
             "updated_at": "2026-12-14T21:25:02Z", "body": "No backfill for the new column"}])
        self.put("issue-comments.json", [
            {"user": {"login": "jorge"}, "updated_at": "2026-12-14T21:05:00Z", "html_url": "https://x/pull/7#c1",
             "body": "<!-- qa-evidence 0123456789abcdef -->\n## QA: 5 of 5 criteria pass"},
            {"user": {"login": "jorge"}, "updated_at": "2026-12-14T21:06:00Z", "body": "/code-review"},
            {"user": {"login": "jorge"}, "updated_at": "2026-12-14T21:07:00Z", "body": "<!-- agent-reply -->\nFixed in abc123."},
            {"user": {"login": "github-actions[bot]"}, "updated_at": "2026-12-14T21:10:00Z", "html_url": "https://x/pull/7#c4",
             "body": "Validação de Jira/branch falhou: o PR deve apontar para 'master'"},
            {"user": {"login": "someone"}, "updated_at": "2026-12-14T20:00:00Z", "body": "an old comment, before the last push"}])

    def test_watch_reports_a_changes_request_on_green_checks(self):
        # issue 158: watch said TIMEOUT green, TEMPO told Jorge the PR was ready, and it merged with the findings open
        self.put_pr824()
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60"),
                         "REVIEW: CHANGES_REQUESTED by github-actions[bot], sonarqubecloud[bot]; 6 new comments since "
                         "the PR opened (someone 1, github-actions[bot] 2, sonarqubecloud[bot] 3)\n")
        # comments only: COMMENTS, and it ends the wait before the window does
        self.put("reviews.json", [])
        self.put("pr.json", PR)
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60"),
                         "COMMENTS: 4 new since the PR opened (someone 1, github-actions[bot] 1, sonarqubecloud[bot] 2)\n")
        # a red check wins: the CI round's collect reads the reviews too
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}]); self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60"), "RED: ci-gate\n")

    def test_watch_waits_for_pending_checks_before_reading_reviews(self):
        self.put_pr824()
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pending"}]); self.put("checks.exit", "8")
        out = self.ci("watch", "--poll", "0.5", "--max", "0.6")  # the last poll reads them: REVIEW wins over TIMEOUT
        self.assertTrue(out.startswith("REVIEW: CHANGES_REQUESTED by "), out)
        self.assertEqual(sum(1 for c in (self.tmp / "calls.txt").read_text().splitlines() if c.endswith("/reviews --paginate")), 1)

    def test_ack_hides_what_was_read_and_a_standing_request_is_not_green(self):
        self.put_pr824()
        ack = self.tmp / "ci" / "reviews-read.txt"
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "ack", "--file", str(ack), "--until", "2026-12-14T21:25:02Z"],
                           capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.stdout, "ACK: 2026-12-14T21:25:02Z\n")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1", "--ack", ack),
                         "TIMEOUT: changes-requested by github-actions[bot], sonarqubecloud[bot] (before 2026-12-14T21:25:02Z); "
                         "green (every check passed; the PR is not merged yet)\n")
        # an earlier ack never moves the cutoff back
        subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "ack", "--file", str(ack), "--until", "2026-12-01T00:00:00Z"],
                       capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(ack.read_text(), "2026-12-14T21:25:02Z\n")
        # a fix pushed after it: the bot approves the new head; nothing stands, the comments are old
        self.put("reviews.json", [
            {"user": {"login": "github-actions[bot]"}, "state": "CHANGES_REQUESTED", "submitted_at": "2026-12-14T21:20:00Z", "body": ""},
            {"user": {"login": "github-actions[bot]"}, "state": "APPROVED", "submitted_at": "2026-12-15T08:30:00Z", "body": "ok"}])
        self.put("pr.json", PR)
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1", "--ack", ack),
                         "TIMEOUT: green (every check passed; the PR is not merged yet)\n")

    def test_a_new_commit_never_hides_a_comment_that_was_not_acked(self):
        # review of PR 160: RED at 10:05, the round's collect read nothing, a bot commented at 10:08 while TEMPO fixed
        # the check, the fix was pushed at 10:20. The head's date moved past the comment: it was never reported, and a
        # changes request from that window passed as already handled.
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        ack = self.tmp / "ci" / "reviews-read.txt"
        subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "ack", "--file", str(ack), "--until", "2026-12-15T10:00:00Z"],
                       capture_output=True, text=True, env=self.env, timeout=60, check=True)
        self.put("reviews.json", [{"user": {"login": "coderabbit[bot]"}, "state": "CHANGES_REQUESTED",
                                   "submitted_at": "2026-12-15T10:07:00Z", "body": ""}])
        self.put("review-comments.json", [])
        self.put("issue-comments.json", [{"user": {"login": "coderabbit[bot]"}, "updated_at": "2026-12-15T10:08:00Z",
                                          "body": "Bug: null deref in foo.py:12"}])
        self.put("pr.json", {**PR, "headRefOid": "fix1020", "reviewDecision": "CHANGES_REQUESTED"})
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60", "--ack", ack),
                         "REVIEW: CHANGES_REQUESTED by coderabbit[bot]; 1 new comments since 2026-12-15T10:00:00Z "
                         "(coderabbit[bot] 1)\n")
        self.assertNotIn("/commits/", (self.tmp / "calls.txt").read_text())  # the head's date plays no part
        # once acked, the request that still stands is stale, and only then
        subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "ack", "--file", str(ack), "--until", "2026-12-15T10:08:00Z"],
                       capture_output=True, text=True, env=self.env, timeout=60, check=True)
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1", "--ack", ack),
                         "TIMEOUT: changes-requested by coderabbit[bot] (before 2026-12-15T10:08:00Z); "
                         "green (every check passed; the PR is not merged yet)\n")

    def test_merged_names_what_was_still_open(self):
        self.put_pr824()
        self.put("pr.json", {**PR, "state": "MERGED", "reviewDecision": "CHANGES_REQUESTED"})
        out = self.ci("watch", "--poll", "5", "--max", "60").splitlines()
        self.assertEqual(out[-1], f"MERGED: {PR['url']}")
        self.assertTrue(out[0].startswith("REVIEW-OPEN: REVIEW: CHANGES_REQUESTED by github-actions[bot], sonarqubecloud[bot]"), out)
        # nothing open: the merge line alone; reviews unreadable: a WARN, and the merge still reported
        for f in ("reviews.json", "review-comments.json", "issue-comments.json"):
            self.put(f, [])
        self.put("pr.json", {**PR, "state": "MERGED"})
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60"), f"MERGED: {PR['url']}\n")
        self.put("review-comments.err", "gh: Not Found (HTTP 404)\n")
        out = self.ci("watch", "--poll", "5", "--max", "60").splitlines()
        self.assertEqual(out, ["WARN: reviews not read: gh api repos/{owner}/{repo}/pulls/7/comments: gh: Not Found (HTTP 404)",
                               f"MERGED: {PR['url']}"])
        # on an open green PR, unread reviews are not green
        self.put("pr.json", PR)
        self.assertIn("TIMEOUT: pending (reviews not read:", self.ci("watch", "--poll", "0.1", "--max", "0.1"))

    def test_collect_writes_the_reviews_and_comments(self):
        self.put_pr824()
        out = self.tmp / "ci" / "round-1.md"
        self.assertEqual(self.ci("collect", "--out", out, "--lines", "5"),
                         f"CI: {out}  FAILED: 0  BLOCKING: 0  NO-EVIDENCE: NIL  CANCELLED: 0  REVIEW: github-actions[bot], "
                         "sonarqubecloud[bot]  COMMENTS: 6  UNTIL: 2026-12-14T21:25:02Z\n")
        text = out.read_text()
        self.assertIn("## PR reviews and comments since the PR opened", text)
        self.assertIn("an old comment", text)  # no ack yet: everything counts
        self.assertIn("1 alto: BUG001 account_move_payment.py:51", text)
        self.assertIn("### inline comment by sonarqubecloud[bot] at 2026-12-14T21:25:01Z migrations/18.0.2/pre.py:3", text)
        self.assertIn("models/move.py:40", text)
        self.assertIn("o PR deve apontar para 'master'", text)
        for ours in ("qa-evidence", "/code-review", "Fixed in abc123"):
            self.assertNotIn(ours, text)

    def test_approvals_reads_rulesets_and_classic_protection(self):
        def approvals():
            r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "approvals", "--base", "main", "--repo", str(self.tmp)],
                               capture_output=True, text=True, env=self.env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return r.stdout
        self.put("rules.json", []); self.put("protection.err", "gh: Branch not protected (HTTP 404)\n")
        self.assertEqual(approvals(), "APPROVALS: 0\n")
        self.put("rules.json", [{"type": "deletion"}, {"type": "pull_request", "parameters": {"required_approving_review_count": 1}}])
        self.assertEqual(approvals(), "APPROVALS: 1  FROM: rules\n")
        (self.tmp / "protection.err").unlink()
        self.put("protection.json", {"required_pull_request_reviews": {"required_approving_review_count": 2}})
        self.assertEqual(approvals(), "APPROVALS: 2  FROM: protection\n")
        self.put("rules.json", []); self.put("protection.err", "gh: Must have admin rights to Repository. (HTTP 403)\n")
        self.assertEqual(approvals(), "APPROVALS: UNKNOWN  WHY: gh api repos/{owner}/{repo}/branches/main/protection: gh: Must have admin rights to Repository. (HTTP 403)\n")
        self.put("rules.json", [{"type": "pull_request", "parameters": {"required_approving_review_count": 0, "require_code_owner_review": True}}])
        # protection unread: it may ask for more than the code owners
        self.assertEqual(approvals(), "APPROVALS: UNKNOWN  WHY: gh api repos/{owner}/{repo}/branches/main/protection: gh: Must have admin rights to Repository. (HTTP 403)\n")
        self.put("protection.err", "gh: Branch not protected (HTTP 404)\n")
        self.assertEqual(approvals(), "APPROVALS: 0 CODE-OWNER: only for owned paths\n")
        (self.tmp / "protection.err").unlink()  # classic protection asks for code owners, count 0
        self.put("protection.json", {"required_pull_request_reviews": {"required_approving_review_count": 0, "require_code_owner_reviews": True}})
        self.put("rules.json", [])
        self.assertEqual(approvals(), "APPROVALS: 0 CODE-OWNER: only for owned paths\n")
        self.put("rules.json", [{"type": "pull_request", "parameters": {"required_approving_review_count": 1}}])
        self.assertEqual(approvals(), "APPROVALS: 1  FROM: rules\n")  # a count above 0 wins over the code owners
        self.put("protection.json", {"required_pull_request_reviews": {"required_approving_review_count": 2}})
        self.put("rules.json", [{"type": "pull_request", "parameters": {"required_approving_review_count": 0, "require_code_owner_review": True}}])
        self.put("protection.err", "gh: Must have admin rights to Repository. (HTTP 403)\n")
        # the rulesets call fails: the protection still answers, and UNKNOWN only when it finds none
        self.put("rules.err", "gh: Not Found (HTTP 404)\n")
        (self.tmp / "protection.err").unlink()
        self.assertEqual(approvals(), "APPROVALS: 2  FROM: protection\n")
        self.put("protection.err", "gh: Branch not protected (HTTP 404)\n")
        self.assertEqual(approvals(), "APPROVALS: UNKNOWN  WHY: gh api repos/{owner}/{repo}/rules/branches/main: gh: Not Found (HTTP 404)\n")

    def test_watch_passes_a_check_known_red_on_the_base_and_names_it(self):
        # issue 159: SonarCloud failed on every PR into the base; the orchestrator called RED green on its own
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}, {"name": "SonarCloud", "bucket": "fail"}])
        self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60", "--known-red", self.tmp / "none.txt"), "RED: SonarCloud\n")
        self.put("known-red.txt", "SonarCloud\n\n")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1", "--known-red", self.tmp / "known-red.txt"),
                         "TIMEOUT: green (every check passed; the PR is not merged yet); red on the base too: SonarCloud\n")
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}, {"name": "SonarCloud", "bucket": "fail"}])
        self.assertEqual(self.ci("watch", "--poll", "5", "--max", "60", "--known-red", self.tmp / "known-red.txt"), "RED: ci-gate\n")

    def test_watch_survives_gh_that_does_not_answer(self):
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\necho 'connection refused' >&2\nexit 1\n")
        self.assertIn("TIMEOUT: pending (gh did not answer", self.ci("watch", "--poll", "0.1", "--max", "0.05"))  # one blip: --max under --poll, so the first look is the last
        # #191: the checks call is the first to fail; it used to read the failure as "no checks" and go on
        self.assertIn("ERROR: gh did not answer in the window: gh pr checks: connection refused",
                      self.ci("watch", "--poll", "0.05", "--max", "0.3"))

    def test_watch_waits_for_a_required_check_that_has_not_reported(self):
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}]); self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1", "--require", "ai-review").splitlines()[-1],
                         "TIMEOUT: pending ai-review; red so far: ci-gate")

    def test_watch_splits_a_require_list_on_commas_and_spaces(self):
        # PD-1752: `--require ci-gate,ai-review` was one name that never reported, so a red waited out --max
        self.assertEqual(tempo_ci.required_names(["ci-gate,ai-review", "lint  ci-gate", ""]), ["ci-gate", "ai-review", "lint"])
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}, {"name": "ai-review", "bucket": "pass"}])
        self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1", "--require", "ci-gate,ai-review"), "RED: ci-gate\n")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.1", "--require", "ci-gate, ai-review"), "RED: ci-gate\n")

    def test_watch_warns_once_about_a_required_check_that_never_reported(self):
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        out = self.ci("watch", "--poll", "0.05", "--max", "0.3", "--require", "ai-reveiw")
        self.assertEqual(out.count("WARN: every other check has finished but ai-reveiw never reported"), 1, out)
        self.assertIn("reported: ci-gate", out)
        self.assertTrue(out.endswith("TIMEOUT: pending ai-reveiw\n"), out)  # the verdict is unchanged
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pending"}])  # still running: no hint yet
        self.assertNotIn("WARN", self.ci("watch", "--poll", "0.1", "--max", "0.1", "--require", "ai-review"))
        self.put("checks.json", [])  # nothing reported: no hint either
        self.assertNotIn("WARN", self.ci("watch", "--poll", "0.1", "--max", "0.1", "--require", "ai-review"))

    def test_gh_decodes_utf8_and_reads_a_missing_stream_as_empty(self):
        from unittest import mock
        done = subprocess.CompletedProcess(["gh"], 0, stdout=None, stderr=None)
        with mock.patch.object(tempo_ci.subprocess, "run", return_value=done) as run:
            self.assertEqual(tempo_ci.gh(".", "pr", "view"), "")
        self.assertEqual((run.call_args.kwargs["encoding"], run.call_args.kwargs["errors"]), ("utf-8", "replace"))
        with mock.patch.object(tempo_ci.subprocess, "run", return_value=subprocess.CompletedProcess(["gh"], 1, None, None)):
            with self.assertRaisesRegex(RuntimeError, "gh pr view: exit 1"):
                tempo_ci.gh(".", "pr", "view")
        (self.tmp / "bin" / "gh").write_bytes(b"#!/bin/sh\nprintf '{\"title\": \"caf\\303\\251 \\377\"}'\n")
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual(json.loads(tempo_ci.gh(str(self.tmp), "pr", "view"))["title"], "caf\u00e9 \ufffd")

    def test_a_gh_error_names_the_cause_not_the_hint(self):
        # #192: with a bad token the last line was gh's hint, and the HTTP 401 was lost
        from unittest import mock
        gh = self.tmp / "bin" / "gh"
        with mock.patch.dict(os.environ, self.env):
            gh.write_text("#!/bin/sh\necho 'HTTP 401: Bad credentials (https://api.github.com/graphql)' >&2\n"
                          "echo 'Try authenticating with:  gh auth login -h github.com' >&2\nexit 1\n")
            with self.assertRaisesRegex(RuntimeError, r"^gh pr view: HTTP 401: Bad credentials \(https://api.github.com/graphql\)$"):
                tempo_ci.pr_view(str(self.tmp), "7")
            gh.write_text("#!/bin/sh\necho 'To get started with GitHub CLI, please run:  gh auth login' >&2\n"
                          "echo 'Alternatively, populate the GH_TOKEN environment variable with a GitHub API authentication token.' >&2\nexit 4\n")
            with self.assertRaisesRegex(RuntimeError, "^gh pr view: To get started with GitHub CLI"):  # only hints: the first
                tempo_ci.pr_view(str(self.tmp), "7")
        self.assertEqual(tempo_ci.gh_cause("\nerror connecting to api.github.com\ncheck your internet connection\n"),
                         "error connecting to api.github.com")
        self.assertIsNone(tempo_ci.gh_cause(""))

    def test_pr_checks_tells_no_checks_from_a_gh_failure(self):
        # #191: exit 1 with nothing on stdout is gh's generic failure too (bad token, HTTP 5xx, rate limit), not "no checks"
        from unittest import mock
        gh = self.tmp / "bin" / "gh"
        with mock.patch.dict(os.environ, self.env):
            gh.write_text("#!/bin/sh\necho 'HTTP 401: Bad credentials (https://api.github.com/graphql)' >&2\nexit 1\n")
            with self.assertRaisesRegex(RuntimeError, "gh pr checks: HTTP 401: Bad credentials"):
                tempo_ci.pr_checks(str(self.tmp), "7")
            self.assertIn("error", tempo_ci.snapshot_one(str(self.tmp), "7"))
            gh.write_text("#!/bin/sh\necho \"no checks reported on the 'feat' branch\" >&2\nexit 1\n")
            self.assertEqual(tempo_ci.pr_checks(str(self.tmp), "7"), [])
            gh.write_text("#!/bin/sh\necho '[{\"name\": \"ci\", \"bucket\": \"fail\"}]'\nexit 0\n")
            self.assertEqual(tempo_ci.pr_checks(str(self.tmp), "7"), [{"name": "ci", "bucket": "fail"}])

    def test_collect_writes_log_tails_and_blocking_findings(self):
        self.put("checks.json", [
            {"name": "flutter (core)", "bucket": "fail", "state": "FAILURE", "link": "https://g/o/r/actions/runs/9/job/11"},
            {"name": "ai-review", "bucket": "fail", "state": "FAILURE", "link": "https://g/o/r/pull/7"},
            {"name": "server", "bucket": "pass", "state": "SUCCESS", "link": "https://g/o/r/actions/runs/9/job/12"}])
        self.put("checks.exit", "1")
        self.put("log.txt", "\n".join(f"line {i}" for i in range(200)) + "\nExpected: 2 Actual: 3\n")
        self.put("runs.json", [{"databaseId": 41, "workflowName": "pr-tests"}, {"databaseId": 42, "workflowName": "pr-review"}])
        self.put("review.json", {"findings": [
            {"severity": "HIGH", "file": "lib/a.dart", "line": 4, "title": "Null crash", "detail": "x is null on logout"},
            {"severity": "MEDIUM", "file": "lib/b.dart", "line": 1, "title": "Naming"}]})
        out = self.tmp / "ci" / "round-1.md"
        self.assertEqual(self.ci("collect", "--out", out, "--lines", "5"),
                         f"CI: {out}  FAILED: 2  BLOCKING: 1  NO-EVIDENCE: NIL  CANCELLED: 0{NONE}\n")
        text = out.read_text()
        self.assertIn("Expected: 2 Actual: 3", text)
        self.assertNotIn("line 150", text)  # only the tail
        self.assertIn("HIGH lib/a.dart:4 Null crash: x is null on logout", text)
        self.assertNotIn("Naming", text)
        self.assertIn("run view --job 11 --log-failed", (self.tmp / "calls.txt").read_text())
        self.put("log.fail", "")  # #202: one failed log read is tried again, not counted as NO-EVIDENCE
        self.assertIn("NO-EVIDENCE: NIL", self.ci("collect", "--out", out, "--lines", "5"))
        self.assertIn("Expected: 2 Actual: 3", out.read_text())
        self.assertNotIn("log not read", out.read_text())
        (self.tmp / "review.json").unlink()  # an indeterminate review: red, and nothing to fix
        self.assertIn("NO-EVIDENCE: ai-review", self.ci("collect", "--out", out))
        self.assertIn("no run of this PR has an artifact named ai-review", out.read_text())

    def test_collect_reads_a_self_cancelled_job_and_skips_its_cancelled_siblings(self):
        # pr-tests cancels its own run on a failure: the failing job ends cancelled and --log-failed prints nothing
        self.put("checks.json", [
            {"name": "server-int", "bucket": "cancel", "state": "CANCELLED", "link": "https://g/o/r/actions/runs/9/job/11"},
            {"name": "client (apps/coach 0/6)", "bucket": "cancel", "state": "CANCELLED", "link": "https://g/o/r/actions/runs/9/job/12"}])
        self.put("checks.exit", "1")
        self.put("job-11.json", {"steps": [
            {"name": "Run pnpm build", "conclusion": "success", "started_at": "2026-11-25T10:00:00Z", "completed_at": "2026-11-25T10:00:20Z"},
            {"name": "Run pnpm test:int", "conclusion": "failure", "started_at": "2026-11-25T10:00:21Z", "completed_at": "2026-11-25T10:03:00Z"},
            {"name": "Run gh run cancel", "conclusion": "cancelled", "started_at": "2026-11-25T10:03:00Z", "completed_at": "2026-11-25T10:03:01Z"}]})
        self.put("job-12.json", {"steps": [{"name": "Test the shard", "conclusion": "cancelled"}]})
        # gh run view --log names every step UNKNOWN STEP: the failed step's lines are found by its time window
        self.put("joblog.txt", "server-int\tUNKNOWN STEP\t﻿2026-11-25T10:00:10.1Z built ok\n"
                 "server-int\tUNKNOWN STEP\t2026-11-25T10:01:00.1Z FAIL src/a.int-spec.ts > lists rows\n"
                 "server-int\tUNKNOWN STEP\t2026-11-25T10:02:59.9Z expected 2 to be 3\n"
                 "server-int\tUNKNOWN STEP\t2026-11-25T10:03:01.5Z ##[error]The operation was canceled.\n")
        out = self.tmp / "r.md"
        self.assertEqual(self.ci("collect", "--out", out), f"CI: {out}  FAILED: 2  BLOCKING: 0  NO-EVIDENCE: NIL  CANCELLED: 1{NONE}\n")
        text = out.read_text()
        self.assertIn("failed step: Run pnpm test:int", text)
        self.assertIn("FAIL src/a.int-spec.ts > lists rows", text)
        self.assertIn("expected 2 to be 3", text)
        self.assertNotIn("built ok", text)  # only the failed step's lines
        self.assertNotIn("operation was canceled", text)
        self.assertNotIn("2026-11-25T10:01:00", text)  # timestamps dropped
        self.assertIn("cancelled with no failed step of its own", text)
        # a failed step with no lines in its window is no evidence; with nothing else in the round, nothing is
        self.put("joblog.txt", "")
        self.assertEqual(self.ci("collect", "--out", out),
                         f"CI: {out}  FAILED: 2  BLOCKING: 0  NO-EVIDENCE: server-int, client (apps/coach 0/6)  CANCELLED: 0{NONE}\n")
        self.assertNotIn("Run pnpm test:int (the job then cancelled its own run, so it shows as cancelled)\n- cancelled", out.read_text())
        # no job failed on its own (a runner died, or every job was stopped): that is NO-EVIDENCE again
        self.put("job-11.json", {"steps": [{"name": "Run pnpm test:int", "conclusion": "cancelled"}]})
        self.assertEqual(self.ci("collect", "--out", out),
                         f"CI: {out}  FAILED: 2  BLOCKING: 0  NO-EVIDENCE: server-int, client (apps/coach 0/6)  CANCELLED: 0{NONE}\n")

    def test_collect_keeps_the_failed_steps_own_lines_not_a_noisy_neighbour(self):
        # Issue 197: lint passed with many warnings in the same second typecheck started; typecheck then died of
        # out-of-memory (no test failure line, only its exit code) and its fail-fast step cancelled the run.
        # The round file showed the lint warnings ("0 errors"), and the round was read as all-cancelled.
        self.put("checks.json", [
            {"name": "server", "bucket": "cancel", "state": "CANCELLED", "link": "https://g/o/r/actions/runs/9/job/11"},
            {"name": "client", "bucket": "cancel", "state": "CANCELLED", "link": "https://g/o/r/actions/runs/9/job/12"}])
        self.put("checks.exit", "1")
        self.put("job-11.json", {"steps": [
            {"name": "Run pnpm lint", "conclusion": "success", "started_at": "2026-12-18T08:55:34Z", "completed_at": "2026-12-18T08:55:35Z"},
            {"name": "Run pnpm typecheck", "conclusion": "failure", "started_at": "2026-12-18T08:55:35Z", "completed_at": "2026-12-18T08:58:34Z"},
            {"name": "Run gh run cancel 9", "conclusion": "success", "started_at": "2026-12-18T08:58:34Z", "completed_at": "2026-12-18T08:58:36Z"}]})
        self.put("job-12.json", {"steps": [{"name": "Test the shard", "conclusion": "cancelled"}]})
        row = "server\tUNKNOWN STEP\t{} {}\n"
        log = row.format("2026-12-18T08:55:34.1Z", "##[group]Run pnpm lint")
        log += "".join(row.format("2026-12-18T08:55:35.3Z", f"##[warning]src/a{i}.ts:1:1: Unused variable") for i in range(60))
        log += row.format("2026-12-18T08:55:35.3Z", "Found 60 warnings and 0 errors.")
        log += row.format("2026-12-18T08:55:35.4Z", "##[group]Run pnpm typecheck")
        log += row.format("2026-12-18T08:55:35.7Z", "$ node --max-old-space-size=4096 tsc --noEmit")
        log += row.format("2026-12-18T08:57:08.7Z", "FATAL ERROR: Ineffective mark-compacts near heap limit")
        log += row.format("2026-12-18T08:58:34.9Z", "##[error]Process completed with exit code 134.")
        log += row.format("2026-12-18T08:58:34.9Z", "##[group]Run gh run cancel 9")
        log += row.format("2026-12-18T08:58:36.1Z", "Request to cancel workflow 9 submitted.")
        self.put("joblog.txt", log)
        out = self.tmp / "r.md"
        self.assertEqual(self.ci("collect", "--out", out), f"CI: {out}  FAILED: 2  BLOCKING: 0  NO-EVIDENCE: NIL  CANCELLED: 1{NONE}\n")
        text = out.read_text()
        self.assertIn("failed step: Run pnpm typecheck (this job failed on its own", text)
        self.assertIn("FATAL ERROR: Ineffective mark-compacts near heap limit", text)
        self.assertIn("exit code 134", text)
        self.assertNotIn("Unused variable", text)
        self.assertNotIn("0 errors", text)
        self.assertNotIn("Request to cancel", text)
        # no header names the step (an older runner): the part with the runner's error still wins over the longer one
        self.put("joblog.txt", log.replace("##[group]Run pnpm typecheck", "##[group]Run typecheck"))
        self.ci("collect", "--out", out)
        text = out.read_text()
        self.assertIn("FATAL ERROR", text)
        self.assertNotIn("Unused variable", text)

    def put_composite(self):
        """A fail-fast job whose failed step is a composite action: its inner steps print their own `##[group]Run`
        headers inside the step's span, and the failure is in an inner one (review of #197)."""
        self.put("checks.json", [
            {"name": "server", "bucket": "cancel", "state": "CANCELLED", "link": "https://g/o/r/actions/runs/9/job/11"}])
        self.put("checks.exit", "1")
        self.put("job-11.json", {"steps": [
            {"name": "Run ./.github/actions/test", "conclusion": "failure", "started_at": "2026-12-18T08:55:35Z", "completed_at": "2026-12-18T08:58:34Z"},
            {"name": "Run gh run cancel 9", "conclusion": "success", "started_at": "2026-12-18T08:58:34Z", "completed_at": "2026-12-18T08:58:36Z"}]})
        row = "server\tUNKNOWN STEP\t{} {}\n"
        log = row.format("2026-12-18T08:55:35.1Z", "##[group]Run ./.github/actions/test")
        log += row.format("2026-12-18T08:55:35.1Z", "with:")
        log += row.format("2026-12-18T08:55:35.1Z", "  shard: 1")
        log += row.format("2026-12-18T08:55:35.1Z", "##[endgroup]")
        log += row.format("2026-12-18T08:55:35.2Z", "##[group]Run pnpm test")
        log += row.format("2026-12-18T08:55:35.2Z", "pnpm test")
        log += row.format("2026-12-18T08:55:35.2Z", "##[endgroup]")
        log += row.format("2026-12-18T08:57:08.7Z", " FAIL  src/a.test.ts > saves")
        log += row.format("2026-12-18T08:58:33.9Z", "##[error]Process completed with exit code 1.")
        log += row.format("2026-12-18T08:58:34.5Z", "##[group]Run gh run cancel 9")
        log += row.format("2026-12-18T08:58:34.6Z", "Request to cancel workflow 9 submitted.")
        self.put("joblog.txt", log)

    def test_collect_keeps_a_composite_steps_inner_failure(self):
        self.put_composite()
        out = self.tmp / "r.md"
        self.ci("collect", "--out", out)
        text = out.read_text()
        self.assertIn("failed step: Run ./.github/actions/test (this job failed on its own", text)
        self.assertIn("FAIL  src/a.test.ts > saves", text)
        self.assertIn("exit code 1", text)
        self.assertNotIn("Request to cancel", text)

    def test_collect_ends_the_failed_step_at_its_exit_line_and_keeps_its_failure_past_the_cut(self):
        # Review of #197 (N2): a `run:` step after the failed one shows its command in its header, not its name, so
        # only the failed step's own exit line ends its span; and a long log never cuts the failure lines away.
        self.put("checks.json", [
            {"name": "server", "bucket": "cancel", "state": "CANCELLED", "link": "https://g/o/r/actions/runs/9/job/11"}])
        self.put("checks.exit", "1")
        self.put("job-11.json", {"steps": [
            {"name": "Run pnpm typecheck", "conclusion": "failure", "started_at": "2026-12-18T08:55:35Z", "completed_at": "2026-12-18T08:58:34Z"},
            {"name": "Dump server log on failure", "conclusion": "success", "started_at": "2026-12-18T08:58:34Z", "completed_at": "2026-12-18T08:58:35Z"}]})
        row = "server\tUNKNOWN STEP\t{} {}\n"
        log = row.format("2026-12-18T08:55:35.1Z", "##[group]Run pnpm typecheck")
        log += "".join(row.format("2026-12-18T08:56:00.0Z", f"checking file {i}") for i in range(100))
        log += row.format("2026-12-18T08:57:08.7Z", "FATAL ERROR: Ineffective mark-compacts near heap limit")
        log += row.format("2026-12-18T08:58:34.1Z", "##[error]Process completed with exit code 134.")
        log += row.format("2026-12-18T08:58:34.2Z", "##[group]Run cat server.log")
        log += "".join(row.format("2026-12-18T08:58:34.5Z", f"server: request {i} ok") for i in range(200))
        self.put("joblog.txt", log)
        out = self.tmp / "r.md"
        self.ci("collect", "--out", out, "--lines", "20")
        text = out.read_text()
        self.assertIn("FATAL ERROR: Ineffective mark-compacts near heap limit", text)
        self.assertIn("exit code 134", text)
        self.assertNotIn("server: request", text)
        self.assertNotIn("checking file 3\n", text)  # the cut still applies to the rest
        # a failed log whose failure line sits above the last --lines lines keeps it too
        self.put("log.txt", "server\tTest\t2026-12-18T08:57:08.7Z FAIL  src/a.test.ts > saves\n"
                 + "".join(f"server\tTest\t2026-12-18T08:58:00.0Z teardown {i}\n" for i in range(50)))
        self.ci("collect", "--out", out, "--lines", "20")
        text = out.read_text()
        self.assertIn("FAIL  src/a.test.ts > saves", text)
        self.assertNotIn("teardown 5\n", text)

    def test_collect_tries_each_job_read_again_and_never_calls_an_unread_job_cancelled(self):
        # #202 review: the job's steps and its whole log are read twice too; a job whose log was never read is
        # NO-EVIDENCE, not "cancelled with no failed step of its own" (the #197 misreading).
        self.put_composite()
        out = self.tmp / "r.md"
        for blip in ("job.fail", "joblog.fail"):
            with self.subTest(blip=blip):
                self.put(blip, "1")
                self.assertIn("NO-EVIDENCE: NIL  CANCELLED: 0", self.ci("collect", "--out", out))
                self.assertIn("failed step: Run ./.github/actions/test", out.read_text())
                self.assertNotIn("log not read", out.read_text())
        for blip in ("job.fail", "joblog.fail"):
            with self.subTest(blip=blip, twice=True):
                self.put(blip, "2")
                self.assertIn("NO-EVIDENCE: server  CANCELLED: 0", self.ci("collect", "--out", out))
                text = out.read_text()
                self.assertIn("- log not read:", text)
                self.assertNotIn("cancelled with no failed step of its own", text)

    def test_collect_finds_the_review_run_off_the_head(self):
        # pull_request_target runs on the base's head commit, so no run on the PR head holds the review
        self.put("checks.json", [{"name": "ai-review", "bucket": "fail", "state": "FAILURE",
                                  "link": "https://g/o/r/actions/runs/42"}])
        self.put("runs.json", [{"databaseId": 41, "displayTitle": PR["title"]}])
        self.put("review.json", {"findings": [{"severity": "CRITICAL", "file": "a.ts", "line": 2, "title": "Leak"}]})
        out = self.tmp / "r.md"
        self.assertEqual(self.ci("collect", "--out", out), f"CI: {out}  FAILED: 1  BLOCKING: 1  NO-EVIDENCE: NIL  CANCELLED: 0{NONE}\n")
        downloads = [c for c in (self.tmp / "calls.txt").read_text().splitlines() if c.startswith("run download")]
        self.assertTrue(downloads[0].startswith("run download 42 "), downloads)  # the link's run, tried first
        # no link: the pull_request_target run with the PR's title
        self.put("checks.json", [{"name": "ai-review", "bucket": "fail", "state": "FAILURE", "link": ""}])
        self.put("runs-prt.json", [{"databaseId": 40, "displayTitle": "another PR"}, {"databaseId": 42, "displayTitle": PR["title"]}])
        self.assertEqual(self.ci("collect", "--out", out), f"CI: {out}  FAILED: 1  BLOCKING: 1  NO-EVIDENCE: NIL  CANCELLED: 0{NONE}\n")
        self.assertNotIn("run download 40 ", (self.tmp / "calls.txt").read_text())
        # the review's own run has no artifact (an indeterminate review): an older run's findings do not count
        self.put("checks.json", [{"name": "ai-review", "bucket": "fail", "state": "FAILURE",
                                  "link": "https://g/o/r/actions/runs/43"}])
        self.assertIn("NO-EVIDENCE: ai-review", self.ci("collect", "--out", out))


class MergeAndReview(StubBase):
    """#239, #221: a watch on a PR with green checks never ends `TIMEOUT: green` (green, waiting on merge) while the PR
    has a conflict, is behind its base, or has a changes request standing."""

    def setUp(self):
        super().setUp()
        self.put("view.strict", "")
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        for f in ("reviews.json", "review-comments.json", "issue-comments.json"):
            self.put(f, [])

    def test_watch_reports_a_conflict_that_github_marks_conflicting(self):
        # mergeable CONFLICTING while mergeStateStatus is still being computed (UNKNOWN) or BLOCKED by a rule
        for status in ("UNKNOWN", "BLOCKED"):
            self.put("pr.json", {**PR, "mergeable": "CONFLICTING", "mergeStateStatus": status})
            out = self.ci("watch", "--poll", "0.1", "--max", "0.3")
            self.assertTrue(out.startswith("CONFLICT:"), f"{status}: {out}")

    def test_watch_on_a_green_pr_behind_its_base_is_not_green(self):
        self.put("pr.json", {**PR, "mergeable": "MERGEABLE", "mergeStateStatus": "BEHIND"})
        out = self.ci("watch", "--poll", "0.1", "--max", "0.3")
        self.assertFalse(out.startswith("TIMEOUT"), out)  # a verdict, so TEMPO starts an UPDATE
        self.assertIn("BEHIND", out)

    def test_watch_on_a_green_pr_with_a_handled_changes_request_is_not_green(self):
        # #221: the request was acked (a round handled it), the reviewer has not approved since: not "green, waiting on merge"
        ack = self.tmp / "ci" / "reviews-read.txt"
        subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "ack", "--file", str(ack), "--until", "2026-12-15T10:08:00Z"],
                       capture_output=True, text=True, env=self.env, timeout=60, check=True)
        self.put("reviews.json", [{"user": {"login": "reviewer"}, "state": "CHANGES_REQUESTED",
                                   "submitted_at": "2026-12-15T10:07:00Z", "body": "please fix foo"}])
        self.put("pr.json", {**PR, "mergeable": "MERGEABLE", "reviewDecision": "CHANGES_REQUESTED"})
        out = self.ci("watch", "--poll", "0.1", "--max", "0.3", "--ack", ack)
        self.assertFalse(out.startswith("TIMEOUT: green"), out)

class GreenMax(StubBase):
    """`watch --green-max S` ends `TIMEOUT: green` once the PR has only waited on a merge for S seconds (6.8.1 parks a
    workspace parent then), not at --max."""
    GREEN = "TIMEOUT: green (every check passed; the PR is not merged yet)\n"

    def setUp(self):
        super().setUp()
        self.put("view.strict", "")
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        for f in ("reviews.json", "review-comments.json", "issue-comments.json"):
            self.put(f, [])

    def approved(self, **kw):
        self.put("pr.json", {**PR, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "APPROVED", **kw})

    def test_a_green_approved_mergeable_pr_ends_the_watch_after_the_green_window(self):
        self.approved()
        t = time.time()
        self.assertEqual(self.ci("watch", "--poll", "0.2", "--max", "60", "--green-max", "0.5"), self.GREEN)
        self.assertLess(time.time() - t, 30)  # not the 60 s window

    def test_a_repo_with_no_review_rule_counts_as_approved(self):
        self.approved(reviewDecision="")
        self.assertEqual(self.ci("watch", "--poll", "0.2", "--max", "60", "--green-max", "0.5"), self.GREEN)

    def test_without_green_max_the_watch_waits_out_max(self):
        self.approved()
        t = time.time()
        self.assertEqual(self.ci("watch", "--poll", "0.2", "--max", "1.5"), self.GREEN)
        self.assertGreaterEqual(time.time() - t, 1.0)

    def test_review_required_never_ends_the_window(self):
        self.approved(reviewDecision="REVIEW_REQUIRED")
        t = time.time()
        self.assertEqual(self.ci("watch", "--poll", "0.2", "--max", "1.5", "--green-max", "0.3"), self.GREEN)
        self.assertGreaterEqual(time.time() - t, 1.0)  # it ran to --max

    def test_a_standing_changes_request_never_ends_the_window(self):
        self.approved(reviewDecision="CHANGES_REQUESTED")
        out = self.ci("watch", "--poll", "0.2", "--max", "1.5", "--green-max", "0.3")
        self.assertFalse(out.startswith("TIMEOUT: green"), out)

    def test_a_conflict_and_a_behind_base_end_in_their_own_verdicts(self):
        self.approved(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        self.assertTrue(self.ci("watch", "--poll", "0.2", "--max", "5", "--green-max", "0.3").startswith("CONFLICT:"))
        self.approved(mergeStateStatus="BEHIND")
        self.assertTrue(self.ci("watch", "--poll", "0.2", "--max", "5", "--green-max", "0.3").startswith("BEHIND:"))

    def test_a_blocked_merge_state_is_not_waiting_on_a_merge(self):
        # a ruleset GitHub does not show as a review decision: green checks, nothing requested, still not mergeable
        self.approved(reviewDecision="", mergeStateStatus="BLOCKED")
        t = time.time()
        self.assertEqual(self.ci("watch", "--poll", "0.2", "--max", "1.5", "--green-max", "0.3"), self.GREEN)
        self.assertGreaterEqual(time.time() - t, 1.0)  # ran to --max, never ended early

    def test_behind_without_any_check_is_not_waiting_on_a_merge(self):
        self.approved(mergeStateStatus="BEHIND")
        self.put("checks.json", [])
        out = self.ci("watch", "--poll", "0.2", "--max", "1", "--green-max", "0.3")
        self.assertTrue(out.startswith("TIMEOUT: pending"), out)

    def test_a_pending_check_restarts_the_window(self):
        clock = [1000.0]
        head = {"state": "OPEN", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "APPROVED", "url": "u"}
        passed, pending = [{"name": "a", "bucket": "pass"}], [{"name": "a", "bucket": "pending"}]
        # polls every 60 s: green at 0 and 60, pending at 120 (the window starts over), green at 180, 240, 300
        polls = iter([passed, passed, pending, passed, passed, passed])

        def sleep(s):
            clock[0] += s
        fb = {"cutoff": "x", "changes": [], "stale": [], "items": [], "listed": [], "until": "", "reviewers": []}
        out = io.StringIO()
        with mock.patch.object(tempo_ci.time, "time", lambda: clock[0]), mock.patch.object(tempo_ci.time, "sleep", sleep), \
                mock.patch.object(tempo_ci, "pr_checks", lambda *a, **k: next(polls)), \
                mock.patch.object(tempo_ci, "pr_view", lambda *a, **k: head), \
                mock.patch.object(tempo_ci, "pr_feedback", lambda *a, **k: fb), contextlib.redirect_stdout(out):
            tempo_ci.watch(".", "7", 60, 3600, green_max=100)
        # without the restart it ends at 120 s; with it, 120 s after the green at 180 s
        self.assertTrue(out.getvalue().startswith("TIMEOUT: green"), out.getvalue())
        self.assertEqual(clock[0], 1000.0 + 300)


@unittest.skipIf(os.name == "nt", "the gh stub is a script with a shebang")
class Reviewers(StubBase):
    """#278: a reviewer whose verdict is the text of a comment, and checks the team merges past."""
    BOT = {"login": "review-bot", "blocked": ["Changes requested", "Blocked"], "suggestions": ["Approved with suggestions"],
           "approved": ["Approved"]}

    def setUp(self):
        super().setUp()
        self.put("pr.json", {**PR, "url": "https://github.com/o/r/pull/7", "headRefName": "feat/x", "mergeable": "MERGEABLE",
                             "reviewDecision": ""})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        self.push(minutes_ago=5)
        self.rules()

    def ago(self, minutes):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes * 60))

    def push(self, minutes_ago):
        self.put("activity.json", [{"after": "abc123", "timestamp": self.ago(minutes_ago)}, {"after": "old", "timestamp": self.ago(900)}])

    def rules(self, **kw):
        self.put("rules-file.json", {"reviewers": [self.BOT], **kw})

    def comment(self, body, minutes_ago, who="review-bot[bot]"):
        return {"user": {"login": who}, "body": body, "created_at": self.ago(minutes_ago), "updated_at": self.ago(minutes_ago)}

    def look(self, *more):
        return self.ci("watch", "--poll", "0.05", "--max", "0.2", "--rules", self.tmp / "rules-file.json", *more)

    def test_a_blocked_comment_is_a_changes_request_though_every_check_is_green(self):
        self.put("issue-comments.json", [self.comment("## Verdict: BLOCKED\nrisk high, 3 findings", 1)])
        self.assertTrue(self.look().splitlines()[-1].startswith("REVIEW: CHANGES_REQUESTED by review-bot; 1 new comments"), self.look())

    def test_a_blocked_commented_review_is_one_too_and_stands_once_acked(self):
        self.put("reviews.json", [{"user": {"login": "review-bot[bot]"}, "state": "COMMENTED", "body": "Changes requested: 2",
                                   "submitted_at": self.ago(2), "commit_id": "abc123"}])
        self.assertIn("REVIEW: CHANGES_REQUESTED by review-bot", self.look())
        (self.tmp / "ack").write_text(self.ago(1))
        out = self.look("--ack", self.tmp / "ack")
        self.assertTrue(out.startswith("TIMEOUT: changes-requested by review-bot (before "), out)

    def test_it_waits_for_the_answer_to_the_last_push_and_holds_other_comments_meanwhile(self):
        self.put("issue-comments.json", [self.comment("Verdict: Approved", 60), self.comment("nit: rename this", 1, "ana")])
        self.assertEqual(self.look().strip(), "TIMEOUT: pending review by review-bot")

    def test_past_the_wait_it_says_who_has_not_answered(self):
        self.push(minutes_ago=45)
        self.put("issue-comments.json", [self.comment("Verdict: Approved", 60)])
        (self.tmp / "ack").write_text(self.ago(50))
        out = self.look("--ack", self.tmp / "ack")
        self.assertTrue(out.startswith("TIMEOUT: green"), out)
        self.assertIn("reviewers: review-bot has not answered since the last push (before it: approved)", out)
        self.rules(reviewer_wait_minutes=60)
        self.assertEqual(self.look("--ack", self.tmp / "ack").strip(), "TIMEOUT: pending review by review-bot")

    def test_an_approval_with_suggestions_is_named_and_its_findings_block_or_are_listed(self):
        self.put("issue-comments.json", [self.comment("Approved with suggestions", 1)])
        self.put("review-comments.json", [{**self.comment("rename this", 1), "path": "a.py", "line": 3}])
        self.assertTrue(self.look().startswith("COMMENTS: 2 new"), self.look())
        self.rules(open_findings="list")
        out = self.look()
        self.assertTrue(out.startswith("TIMEOUT: green"), out)
        self.assertIn("reviewers: review-bot approved with suggestions; open findings, listed only: 2 (review-bot[bot] 2)", out)
        self.put("issue-comments.json", [self.comment("Approved with suggestions", 2), self.comment("why not a set?", 1, "ana")])
        self.assertTrue(self.look().startswith("COMMENTS: 1 new"), "a person's comment always stops")
        self.put("issue-comments.json", [self.comment("Blocked", 1)])
        self.assertTrue(self.look().startswith("REVIEW: CHANGES_REQUESTED by review-bot"), "a blocked verdict always stops")

    def test_a_progress_comment_is_no_answer_unless_no_text_is_configured(self):
        self.put("issue-comments.json", [self.comment("Review in progress...", 1)])
        self.assertEqual(self.look().strip(), "TIMEOUT: pending review by review-bot")
        self.rules(reviewers=[{"login": "review-bot"}], open_findings="list")
        self.assertIn("reviewers: review-bot commented, no verdict", self.look())

    def test_an_unreadable_push_time_falls_back_to_the_commit(self):
        self.put("activity.json", [])
        self.put("commit.json", {"commit": {"committer": {"date": self.ago(45)}}})
        self.assertIn("has not answered since the last push", self.look())

    def test_a_late_review_of_the_old_commit_does_not_answer_the_new_push(self):
        self.put("reviews.json", [{"user": {"login": "review-bot"}, "state": "COMMENTED", "body": "Approved", "submitted_at": self.ago(1), "commit_id": "OLD"}])
        self.rules(open_findings="list")
        self.assertEqual(self.look().strip(), "TIMEOUT: pending review by review-bot")

    def test_without_an_activity_log_a_verdict_from_before_the_checks_began_is_old(self):
        self.put("activity.json", [])
        self.put("commit.json", {"commit": {"committer": {"date": self.ago(10)}}})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass", "startedAt": self.ago(2), "completedAt": self.ago(1)}])
        self.put("issue-comments.json", [self.comment("Approved", 5)])
        self.assertEqual(self.look().strip(), "TIMEOUT: pending review by review-bot")

    def test_the_wait_counts_from_the_end_of_slow_checks(self):
        self.push(minutes_ago=45)
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass", "startedAt": self.ago(44), "completedAt": self.ago(1)}])
        self.assertEqual(self.look().strip(), "TIMEOUT: pending review by review-bot")

    def test_a_later_comment_never_hides_a_formal_review(self):
        def report(state, body, **bot):
            self.rules(reviewers=[{**self.BOT, **bot} if not bot.get("plain") else {"login": "review-bot"}])
            self.put("threads.json", {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": []}}}}})
            self.put("reviews.json", [{"user": {"login": "review-bot"}, "state": state, "body": "", "submitted_at": self.ago(3), "commit_id": "abc123"}])
            self.put("issue-comments.json", [self.comment(body, 1)])
            return self.ci("reviewers", "--rules", self.tmp / "rules-file.json").splitlines()[0]
        self.assertIn("review-bot: blocked", report("CHANGES_REQUESTED", "see my note", plain=True))
        self.assertIn("review-bot: approved", report("APPROVED", "thanks!", plain=True))
        self.assertIn("review-bot: blocked", report("CHANGES_REQUESTED", "Approved"))

    def test_settle_leaves_out_an_ignored_check_and_names_a_failed_one(self):
        self.rules(reviewers=[], ignored_checks=["slow", "web"])
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}, {"name": "slow", "bucket": "pending"}, {"name": "web", "bucket": "fail"}])
        out = self.ci("settle", "--poll", "0.05", "--max", "0.2", "--rules", self.tmp / "rules-file.json").splitlines()
        self.assertIn("red 0  ignored red checks: web", out[0])
        self.assertTrue(out[-1].startswith("SETTLED: 1 PRs, none pending; red: 0 new"), out)

    def test_merged_names_the_verdict(self):
        self.put("pr.json", {**PR, "state": "MERGED", "url": "https://github.com/o/r/pull/7"})
        self.put("issue-comments.json", [self.comment("Verdict: Approved", 1)])
        out = self.look().splitlines()
        self.assertEqual(out[-2:], ["REVIEWERS: review-bot approved", "MERGED: https://github.com/o/r/pull/7"])

    def test_an_ignored_check_is_never_waited_for_nor_red_and_is_named(self):
        self.rules(reviewers=[], ignored_checks=["web (chrome)", "slow"])
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}, {"name": "web (chrome)", "bucket": "fail"}, {"name": "slow", "bucket": "pending"}])
        out = self.look()
        self.assertTrue(out.startswith("TIMEOUT: green"), out)
        self.assertIn("ignored red checks: web (chrome)", out)
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}, {"name": "web (chrome)", "bucket": "fail"}])
        self.assertEqual(self.look().strip(), "RED: ci-gate")
        out = self.ci("collect", "--out", self.tmp / "e.md", "--rules", self.tmp / "rules-file.json")
        self.assertIn("FAILED: 1", out)
        self.assertIn("ignored here (pr.ignored_checks): web (chrome)", (self.tmp / "e.md").read_text())

    def test_no_rules_file_changes_nothing_and_a_broken_one_is_an_error(self):
        out = self.ci("watch", "--poll", "0.05", "--max", "0.2", "--rules", self.tmp / "none.json")
        self.assertEqual(out.strip(), "TIMEOUT: green (every check passed; the PR is not merged yet)")
        for bad in ("{", "[]"):
            (self.tmp / "rules-file.json").write_text(bad)
            self.assertIn("ERROR: --rules", self.ci("watch", "--rules", self.tmp / "rules-file.json", code=1))

    def test_reviewers_lists_each_verdict_and_unresolved_thread(self):
        self.put("issue-comments.json", [self.comment("Blocked", 1)])
        t = lambda done, body: {"isResolved": done, "path": "a.py", "line": None, "originalLine": 3,
                                "comments": {"nodes": [{"author": {"login": "review-bot"}, "body": body, "url": "https://u"}]}}
        page = lambda *n: json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": list(n)}}}}})
        (self.tmp / "threads.json").write_text(page(t(False, "\nmissing migration\nmore"), t(True, "fixed")) + page(t(False, "<!-- agent-reply -->\nx")))
        out = self.ci("reviewers", "--rules", self.tmp / "rules-file.json").splitlines()
        self.assertRegex(out[0], r"^REVIEWER review-bot: blocked \(\d{4}-")
        self.assertEqual(out[1:], ["OPEN a.py:3 review-bot: missing migration  https://u", "REVIEWERS: blocked 1  unanswered 0  open findings 1"])

    HEAD, OTHER = "a1" * 20, "b2" * 20

    def on_a_hex_head(self, **pr):
        self.put("pr.json", {**PR, "url": "https://github.com/o/r/pull/7", "headRefName": "feat/x", "headRefOid": self.HEAD,
                             "mergeable": "MERGEABLE", "reviewDecision": "", **pr})
        self.put("activity.json", [{"after": self.HEAD, "timestamp": self.ago(5)}])

    def test_a_comment_for_an_old_sha_is_not_current(self):
        self.on_a_hex_head()
        self.put("issue-comments.json", [self.comment(f"Approved sha={self.OTHER}", 1)])
        self.assertEqual(self.look().strip(), "TIMEOUT: pending review by review-bot")
        # the head's sha answers whatever the time and the case
        for body in (f"Approved sha={self.HEAD.upper()}", f"Approved\nSHA={self.HEAD}", f"Approved sha={self.OTHER} sha={self.HEAD}"):
            self.put("issue-comments.json", [self.comment(body, 60)])
            self.assertIn("; reviewers: review-bot approved", self.look(), body)
        # a later comment for another commit never outranks the verdict on the head
        self.put("issue-comments.json", [self.comment(f"Approved sha={self.HEAD}", 3), self.comment(f"Blocked sha={self.OTHER}", 1)])
        (self.tmp / "ack").write_text(self.ago(0))
        out = self.look("--ack", self.tmp / "ack")
        self.assertTrue(out.startswith("TIMEOUT: green"), out)
        self.assertIn("; reviewers: review-bot approved", out)
        # with no verdict on the head, a blocked one for another commit still requests changes
        self.put("issue-comments.json", [self.comment(f"Blocked sha={self.OTHER}", 1)])
        self.assertTrue(self.look().startswith("REVIEW: CHANGES_REQUESTED by review-bot"))

    def test_an_approval_body_on_the_head_is_not_a_new_comment(self):
        self.put("issue-comments.json", [self.comment("Approved", 1)])
        green = "TIMEOUT: green (every check passed; the PR is not merged yet); reviewers: review-bot approved"
        self.assertEqual(self.look().strip(), green)
        review = lambda state, body, sha="abc123": {"user": {"login": "review-bot"}, "state": state, "body": body,
                                                    "submitted_at": self.ago(1), "commit_id": sha}
        self.put("reviews.json", [review("COMMENTED", "Approved")])
        self.assertEqual(self.look().strip(), green)
        self.put("review-comments.json", [{**self.comment("Approved, but rename this", 1), "path": "a.py", "line": 3}])
        self.assertTrue(self.look().startswith("COMMENTS: 1 new"), self.look())
        self.put("review-comments.json", [])
        for items in ([self.comment("Approved with suggestions", 1)], [self.comment("Approved", 1, "ana")],
                      [self.comment("Approved", 60)]):
            self.put("issue-comments.json", items)
            self.put("reviews.json", [])
            out = self.ci("collect", "--out", self.tmp / "e.md", "--rules", self.tmp / "rules-file.json")
            self.assertIn("COMMENTS: 1 ", out, items)
        self.put("issue-comments.json", [self.comment("Approved", 1)])
        self.put("reviews.json", [review("COMMENTED", "Approved", "OLD")])
        self.assertTrue(self.look().startswith("COMMENTS: 1 new"), self.look())
        # a changes request stays an item whatever its body says
        self.put("reviews.json", [review("CHANGES_REQUESTED", "Cannot be approved yet")])
        out = self.ci("collect", "--out", self.tmp / "e.md", "--rules", self.tmp / "rules-file.json")
        self.assertIn("COMMENTS: 1 ", out)
        self.assertIn("Cannot be approved yet", (self.tmp / "e.md").read_text())
        # left out: only a body that is the approval alone, or whose first or last line is an HTML comment holding only
        # the approval; every other body stays a new comment
        self.on_a_hex_head()
        head = self.HEAD
        prose = "The migration drops a column. Reply with this once it is fixed:\n"
        fenced = lambda x: [f"{prose}```\n{x}\n```", f"{prose}````\n```\n{x}\n```\n````",
                            f"{prose}~~~~\n~~~\n{x}\n~~~\n~~~~", f"{prose}```\n```js\n{x}\n```"]
        spans = lambda x: [f"The migration drops a column. When fixed I post `the marker {x} here`",
                           f"The migration drops a column. When fixed I post ``the marker {x} here``"]
        left = {"Approved": [
            "Approved", "Approved.", "**Approved**", "## Approved", "\u2705 Approved", f"Approved sha={head}",
            f"Approved\nSHA={head}", f"Approved\n\n<!-- sha={head} -->", "The migration is safe.\n\n<!-- Approved -->"],
            "gate=ok": [
            "gate=ok", f"sha={head} gate=ok findings=0", f"<!-- review-bot sha={head} gate=ok findings=0 -->",
            "<!-- review-bot gate=ok findings=3 -->", "<!-- gate=ok -->\n\nNo open findings in `a.py`.",
            "The migration is safe.\r\n\r\n<!-- gate=ok -->\r\n"]}
        kept = {"Approved": [
            "Not approved: the migration is missing", "Cannot be approved yet: data loss", "This isn't **approved**",
            "cannot be\napproved", "I do not think this can be approved: the migration drops a column",
            "Disapproved: data loss", "This can never be approved", "No longer approved: x", "Not (yet) approved: x",
            "Approved? No: data loss", "Approved once the migration is fixed", "Approved\nonce the migration is fixed",
            "> Approved\n\nI take this back", "- [ ] Approved", "Approved.\n\nNo longer approved: x",
            "Not a blocker: approved", "verdict <!-- bot:approved --> for this head",
            "Approved. But only after the migration is fixed", "Approved. But fix the migration first.",
            "Approved. Only once the migration is fixed.", "Approved.\n\nThe migration still drops a column, fix it first",
            "Approved.\n\nI take this back: data loss.", "> The bot said this.\nApproved", "Approved status=withdrawn",
            "~~Approved~~", "!Approved", "`Approved`", "<!-- Approved -->\n\nNo longer approved: x", *fenced("Approved"),
            "Verdict: Approved", "Approved. Nothing else to change", "No notes, not one. Approved",
            "Did not find any issues\n\nApproved", "E2E suite: not run\n\n**Approved**"],
            "gate=ok": [
            "I cannot give gate=ok", "Still missing: gate=ok", "gate=okay", "<!-- write gate=ok here when fixed -->",
            "<!-- not-yet gate=ok -->", "`<!-- gate=ok -->`", *spans("<!-- gate=ok -->"),
            "When fixed I post ``the marker\n<!-- gate=ok -->``", "verdict <!-- gate=ok --> for this head",
            "> <!-- gate=ok -->", "gate=ok gate=fail", "gate=ok gate=0", "gate=ok status=withdrawn",
            "<!-- gate=ok gate=fail -->", "<!-- gate=ok status=withdrawn -->", "<!-- gate=ok -->\n\n<!-- gate=fail -->",
            fenced("<!-- gate=ok -->")[1], f"{prose}```\n<!-- gate=ok -->", f"{prose}\n    <!-- gate=ok -->",
            f"{prose}<!-- the marker for later:\n<!-- gate=ok -->"]}

        def look(body, who, forms):
            """The watch line with the body as a comment and as a COMMENTED review of `who`."""
            for form in forms:
                self.put("issue-comments.json", [self.comment(body, 1, who)] if form == "comment" else [])
                self.put("reviews.json", [{**review("COMMENTED", body, head), "user": {"login": who}}]
                         if form == "review" else [])
                yield form, self.look().strip()

        def judge(body, who, verdict, forms=("comment", "review")):
            for form, out in look(body, who, forms):
                self.assertTrue(out.startswith(verdict), (body, form, out))

        def counted(body, who, forms=("comment", "review")):
            for form, _ in look(body, who, forms):
                out = self.ci("collect", "--out", self.tmp / "e.md", "--rules", self.tmp / "rules-file.json")
                self.assertIn("COMMENTS: 1 ", out, (body, form))

        # the long lists are read in process: one watch run per body would cost minutes
        pr, pushed = {"url": "https://github.com/o/r/pull/7", "headRefOid": head}, self.ago(5)
        for lists, new in ((left, 0), (kept, 1)):
            for text, bodies in lists.items():
                rules = {**tempo_ci.RULES, "reviewers": [{**self.BOT, "approved": [text]}]}
                for body in bodies:
                    for form in ("comment", "review"):
                        got = {"comments": [], "reviews": [], form + "s": [
                            self.comment(body, 1) if form == "comment" else review("COMMENTED", body, head)]}

                        def gh_list(cwd, path, *more):
                            return got["reviews"] if path.endswith("/reviews") else got["comments"] if "/issues/" in path else []
                        with mock.patch.object(tempo_ci, "gh_list", gh_list):
                            fb = tempo_ci.pr_feedback(".", "7", pr, None, rules, pushed)
                        self.assertEqual(len(fb["items"]), new, (body, form))

        # a machine line: an HTML comment with the commit may hold a tool name and other fields
        ci = "ci-actions"
        self.rules(reviewers=[{"login": ci, "approved": ["band=clean"], "suggestions": ["band=adjust"],
                               "blocked": ["gate=fail"]}])
        m = f"<!-- quality-gate:result sha={head} gate=ok band=clean run=1 -->"
        report = "## Report\nNo open findings in `a.py`."
        for body in (m, f"{m}\n{report}", f"{report}\n\n{m}", f"{m.replace('run=1', 'mode=full')}\n{report}"):
            judge(body, ci, "TIMEOUT: green")
        for old, new in (("band=clean", "band=adjust"), ("run=1", "band=low"), ("run=1", "band=clean"),
                         ("run=1", "band=adjust"), ("run=1", "run=1 run=2"), ("quality-gate:result", "write"),
                         (f"sha={head} ", ""), (f"sha={head}", "sha=abc123")):
            judge(f"{m.replace(old, new)}\n{report}", ci, "COMMENTS: 1 new")
        for body in (f"{report}\n`{m}`", f"{report}\n{spans(m)[1]}", f"{report}\n{fenced(m)[1]}"):
            judge(body, ci, "COMMENTS: 1 new")
        for old in ("gate=ok", "run=1"):
            body = f"{m.replace(old, 'gate=fail')}\n{report}"
            judge(body, ci, f"REVIEW: CHANGES_REQUESTED by {ci}")
            counted(body, ci)
        body = f"{m.replace(head, self.OTHER)}\n{report}"
        judge(body, ci, f"TIMEOUT: pending review by {ci}", forms=("comment",))
        counted(body, ci, forms=("comment",))
        self.rules()
        # `list` is unchanged: the approval is listed with the rest
        self.put("issue-comments.json", [self.comment("Approved", 1)])
        self.rules(open_findings="list")
        self.put("reviews.json", [])
        self.assertIn("open findings, listed only: 1", self.look())

    def test_the_approval_check_takes_linear_time(self):
        # in a child process: a check that hangs fails here and does not stop the suite
        code = """if True:
            import sys, time
            sys.path.insert(0, sys.argv[1])
            import tempo_ci

            def check(text, body, what):
                start = time.time()
                tempo_ci.plain_approval({"login": "review-bot", "approved": [text]}, body)
                assert time.time() - start < 2, (what, text, time.time() - start)

            marker = "<!-- gate=ok -->"
            for piece in (" " * 8 + "\\n", " \\n", "> \\n", "<!--", "<!-- x -->", "_", "approved ", "sha=a ", "-_/",
                          "gate=ok ", "a=1 ", "-->", "```\\n"):
                many = piece * (60000 // len(piece))
                for body in ("I did not\\n" + many + "\\nApproved", many, marker + "\\n" + many, many + "\\n" + marker):
                    for text in ("Approved", "gate=ok"):
                        check(text, body, (piece, body[:20]))
            line = "<!-- sha=" + "a" * 40 + " " + " ".join("f%d=x" % i for i in range(8000)) + " gate=ok -->"
            assert len(line) >= 60000, len(line)
            check("gate=ok", line, "machine line")
        """
        r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_closed_pr_with_a_blocked_verdict_on_the_head_asks_to_reopen(self):
        url = "https://github.com/o/r/pull/7"
        closed = {**PR, "url": url, "headRefName": "feat/x", "state": "CLOSED"}
        self.put("pr.json", closed)
        self.put("issue-comments.json", [self.comment("Blocked", 1)])
        reopen = "REVIEW: CHANGES_REQUESTED by review-bot; the PR was closed, reopen it after the fix"
        out = self.look().splitlines()
        self.assertEqual(out[-1], reopen)
        self.assertEqual(out[-2], "REVIEWERS: review-bot blocked")
        self.assertTrue(out[0].startswith("REVIEW-OPEN: "), out)
        self.rules(reviewers=[self.BOT, {**self.BOT, "login": "second-bot"}])
        self.put("issue-comments.json", [self.comment("Blocked", 1), self.comment("Blocked", 1, "second-bot")])
        self.assertEqual(self.look().splitlines()[-1], reopen.replace("review-bot;", "review-bot, second-bot;"))
        self.rules()
        for body, ago in (("Blocked", 60), ("Approved", 1), ("in progress", 1)):
            self.put("issue-comments.json", [self.comment(body, ago)])
            self.assertEqual(self.look().splitlines()[-1], f"CLOSED: {url}", body)
        self.put("issue-comments.json", [self.comment("Blocked", 1)])
        self.put("pr.json", {**closed, "state": "MERGED"})
        self.assertEqual(self.look().splitlines()[-1], f"MERGED: {url}")
        self.put("pr.json", closed)
        self.put("review-comments.err", "gh: Not Found (HTTP 404)\n")
        out = self.look().splitlines()
        self.assertTrue(out[0].startswith("WARN: reviews not read: "), out)
        self.assertEqual(out[1:], [f"CLOSED: {url}"])

        # a changes request never dismissed, on an older commit: the answer on the head decides
        (self.tmp / "review-comments.err").unlink()
        self.on_a_hex_head(state="CLOSED")
        review = lambda state, body, sha, ago: {"user": {"login": "review-bot"}, "state": state, "body": body,
                                                "submitted_at": self.ago(ago), "commit_id": sha}
        old = review("CHANGES_REQUESTED", "", self.OTHER, 30)
        for comments, more in (([self.comment(f"Approved sha={self.HEAD}", 1)], []),
                               ([], [review("COMMENTED", "Approved", self.HEAD, 1)]),
                               ([self.comment("Blocked", 3), self.comment(f"Approved sha={self.HEAD}", 1)], [])):
            self.put("reviews.json", [old, *more])
            self.put("issue-comments.json", comments)
            self.assertEqual(self.look().splitlines()[-1], f"CLOSED: {url}", (comments, more))
        # the block itself on the head: the standing request, a later comment or a later COMMENTED review
        for reviews, comments in (([review("CHANGES_REQUESTED", "", self.HEAD, 3)], [self.comment("Approved", 1)]),
                                  ([old], [self.comment("Blocked", 1)]),
                                  ([old, review("COMMENTED", "Blocked", self.HEAD, 1)], [])):
            self.put("reviews.json", reviews)
            self.put("issue-comments.json", comments)
            self.assertEqual(self.look().splitlines()[-1], reopen, (reviews, comments))


class Settle(StubBase):
    """Issue 170: the end-of-run check over several PRs, each red check named new or pre-existing against its own base."""
    def settle(self, *args, prs=(("7", "."),)):
        a = []
        for pr, repo in prs:
            a += ["--pr", pr, "--repo", str(self.tmp / repo) if repo != "." else str(self.tmp)]
        (self.tmp / "lib").mkdir(exist_ok=True)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "settle", *a, *map(str, args)],
                           capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def two_prs(self):
        main = {**PR, "url": "https://github.com/o/app/pull/7", "baseRefName": "develop"}
        lib = {**PR, "url": "https://github.com/o/lib/pull/3", "baseRefName": "main"}
        self.put("pr-7.json", main); self.put("pr-3.json", lib)
        self.put("checks-7.json", [{"name": "ci-gate", "bucket": "pass"}])
        self.put("checks-3.json", [{"name": "lint", "bucket": "fail"}, {"name": "test", "bucket": "fail"},
                                   {"name": "build", "bucket": "pass"}, {"name": "slow", "bucket": "pending"}])
        self.put("checks-3.exit", "8")

    def test_it_waits_while_any_pr_has_a_check_pending(self):
        self.two_prs()
        out = self.settle("--poll", "0.1", "--max", "0.3", prs=(("7", "."), ("3", "lib")))
        self.assertIn("PR 3 https://github.com/o/lib/pull/3: OPEN  base main  green 1  pending 1  red 2", out)
        self.assertEqual(out.splitlines()[-1], "TIMEOUT: pending 3: slow")  # the pending check of the second PR holds the report back
        self.assertIn("PR 7 https://github.com/o/app/pull/7: OPEN  base develop  green 1  pending 0  red 0", out)

    def test_each_red_check_is_new_or_pre_existing_against_its_own_base(self):
        self.two_prs()
        self.put("checks-3.json", [{"name": "lint", "bucket": "fail"}, {"name": "test", "bucket": "fail"}, {"name": "build", "bucket": "pass"}])
        self.put("checks-3.exit", "1")
        self.put("base-main-runs.json", {"check_runs": [{"name": "lint", "status": "completed", "conclusion": "failure"}, {"name": "test", "status": "completed", "conclusion": "success"}]})
        out = self.settle("--poll", "0.1", "--max", "5", prs=(("7", "."), ("3", "lib")))
        self.assertIn("RED 3 lint: PRE-EXISTING (fails on main)", out)
        self.assertIn("RED 3 test: NEW (passes on main)", out)
        self.assertEqual(out.splitlines()[-1], "SETTLED: 2 PRs, none pending; red: 1 new, 1 pre-existing, 0 unknown")

    def test_a_status_context_and_an_unreadable_base(self):
        self.two_prs()
        self.put("checks-3.json", [{"name": "ai-review", "bucket": "fail"}]); self.put("checks-3.exit", "1")
        self.put("base-main-runs.json", {"check_runs": []})
        self.put("base-main-status.json", {"statuses": [{"context": "ai-review", "state": "failure"}]})
        self.assertIn("RED 3 ai-review: PRE-EXISTING (fails on main)", self.settle("--poll", "0.1", "--max", "5", prs=(("3", "lib"),)))
        self.put("base.err", "HTTP 404")
        out = self.settle("--poll", "0.1", "--max", "5", prs=(("3", "lib"),))
        self.assertIn("RED 3 ai-review: UNKNOWN (could not read main:", out)
        self.assertTrue(out.splitlines()[-1].endswith("0 new, 0 pre-existing, 1 unknown"))

    def test_a_base_check_still_running_or_missing_is_unknown_not_new(self):
        self.two_prs()
        self.put("checks-3.json", [{"name": "lint", "bucket": "fail"}, {"name": "test", "bucket": "fail"}, {"name": "unit", "bucket": "fail"}])
        self.put("checks-3.exit", "1")
        self.put("base-main-runs.json", {"check_runs": [{"name": "lint", "status": "in_progress", "conclusion": None},
                                                         {"name": "test", "status": "completed", "conclusion": None}]})
        self.put("base-main-status.json", {"statuses": []})
        out = self.settle("--poll", "0.1", "--max", "5", prs=(("3", "lib"),))
        self.assertIn("RED 3 lint: UNKNOWN (still running on main)", out)
        self.assertIn("RED 3 test: UNKNOWN (still running on main)", out)
        self.assertIn("RED 3 unit: UNKNOWN (main has no check named unit, so it cannot be compared)", out)
        self.assertTrue(out.splitlines()[-1].endswith("0 new, 0 pre-existing, 3 unknown"))

    def test_a_pr_with_no_checks_is_waited_on_for_the_grace_period_only(self):
        self.two_prs()
        self.put("checks-3.json", [])
        out = self.settle("--poll", "0.1", "--max", "5", "--grace", "0.5", prs=(("3", "lib"),))
        self.assertIn("red 0  none configured", out)
        self.assertEqual(out.splitlines()[-1], "SETTLED: 1 PRs, none pending; red: 0 new, 0 pre-existing, 0 unknown")
        out = self.settle("--poll", "0.1", "--max", "0.3", "--grace", "60", prs=(("3", "lib"),))  # inside the grace the wait goes on
        self.assertEqual(out.splitlines()[-1], "TIMEOUT: pending 3: (no checks reported yet)")

    def test_the_base_is_looked_up_in_the_prs_own_repository(self):
        # issue 170 review: a dependency PR with no checkout was compared against the folder gh ran in
        self.two_prs()
        self.put("checks-3.json", [{"name": "lint", "bucket": "fail"}]); self.put("checks-3.exit", "1")
        self.put("base-main-runs.json", {"check_runs": [{"name": "lint", "status": "completed", "conclusion": "success"}]})
        self.settle("--poll", "0.1", "--max", "5", prs=(("3", "."),))  # the folder is the main repo's
        calls = (self.tmp / "calls.txt").read_text()
        self.assertIn("api repos/o/lib/commits/main/check-runs", calls)
        self.assertNotIn("{owner}", calls)

    def test_a_merged_pr_with_no_checks_says_merged_not_none_configured(self):
        self.two_prs()
        self.put("pr-3.json", {**PR, "url": "https://github.com/o/lib/pull/3", "state": "MERGED", "baseRefName": "main"})
        self.put("checks-3.json", [])
        out = self.settle("--poll", "0.1", "--max", "5", prs=(("3", "lib"),))
        self.assertIn("MERGED  base main  green 0  pending 0  red 0  merged", out)
        self.assertNotIn("none configured", out)

    def test_a_merged_pr_is_not_waited_on(self):
        self.two_prs()
        self.put("pr-3.json", {**PR, "url": "https://github.com/o/lib/pull/3", "state": "MERGED", "baseRefName": "main"})
        out = self.settle("--poll", "0.1", "--max", "5", prs=(("7", "."), ("3", "lib")))
        self.assertTrue(out.splitlines()[-1].startswith("SETTLED: 2 PRs, none pending"), out)  # PR 3 still lists a pending check: it merged
        self.assertIn("PR 3 https://github.com/o/lib/pull/3: MERGED", out)


@unittest.skipIf(os.name == "nt", "the gh stub is a script with a shebang")
class Ready(StubBase):
    """`watch --ready` says when the PR waits on a merge or an approval, and when it cannot get there."""
    URL = "https://github.com/o/r/pull/7"
    MERGE = f"READY: needs-merge {URL}"
    APPROVAL = f"READY: needs-approval {URL}\n"
    BOT = Reviewers.BOT

    def setUp(self):
        super().setUp()
        self.put("view.strict", "")
        self.pr()
        self.checks(("gate", "pass"))
        for f in ("reviews.json", "review-comments.json", "issue-comments.json"):
            self.put(f, [])

    def data(self, **kw):
        return {**PR, "url": self.URL, "baseRefName": "main", "headRefName": "feat/x", "mergeable": "MERGEABLE",
                "reviewDecision": "", "autoMergeRequest": None, **kw}

    def pr(self, name="pr.json", **kw):
        self.put(name, self.data(**kw))

    def checks(self, *pairs):
        self.put("checks.json", [{"name": n, "bucket": b} for n, b in pairs])

    def calls(self, start=""):
        p = self.tmp / "calls.txt"
        return [c for c in (p.read_text().splitlines() if p.exists() else []) if c.startswith(start)]

    def forget(self):
        (self.tmp / "calls.txt").unlink(missing_ok=True)

    def ready(self, by="person", *more, max_s="30"):
        self.forget()
        return self.ci("watch", "--ready", "--merged-by", by, "--poll", "0.1", "--max", max_s, *more)

    def polls(self):
        return [c for c in self.calls("pr view") if " state," in c]

    def timed(self, *args, **kw):
        t = time.time()
        out = self.ready(*args, **kw)
        return out, time.time() - t

    def ago(self, minutes):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes * 60))

    def reviewer(self, minutes_ago=5, body=None, **rules):
        self.put("activity.json", [{"after": "abc123", "timestamp": self.ago(minutes_ago)}])
        self.put("rules-file.json", {"reviewers": [self.BOT], **rules})
        if body:
            self.put("issue-comments.json", [{"user": {"login": "review-bot[bot]"}, "body": body,
                                              "created_at": self.ago(1), "updated_at": self.ago(1)}])
        return "--rules", self.tmp / "rules-file.json"

    def test_a_green_pr_a_person_merges_is_ready_at_once(self):
        self.assertEqual(self.ready(), f"{self.MERGE}; merged by a person\n")
        self.assertLessEqual(len(self.polls()), 2)

    def test_merged_by_defaults_to_auto(self):
        out = self.ci("watch", "--ready", "--poll", "0.1", "--max", "0.4")
        self.assertEqual(out, "TIMEOUT: green (every check passed; the PR is not merged yet)\n")

    def test_an_unanswered_reviewer_holds_ready_inside_the_wait_and_blocks_past_it(self):
        rules = self.reviewer(5)
        self.assertEqual(self.ready("person", *rules, max_s="0.5"), "TIMEOUT: pending review by review-bot\n")
        rules = self.reviewer(45)
        self.assertEqual(self.ready("person", *rules),
                         f"BLOCKED: {self.URL}; review-bot has not answered since the last push (waited 30 min)\n")

    def test_suggestions_are_ready_at_once_under_auto(self):
        rules = self.reviewer(5, "Approved with suggestions\n- a nit", open_findings="list")
        self.assertEqual(self.ready("auto", "--merge-wait", "10", *rules),
                         f"{self.MERGE}; review-bot approved with suggestions\n")
        self.assertEqual(len(self.polls()), 1)

    def test_a_commented_verdict_on_the_head_is_not_blocked(self):
        rules = self.reviewer(5, "looked at it")
        self.put("rules-file.json", {"reviewers": [{"login": "review-bot"}], "open_findings": "list"})
        self.assertEqual(self.ready("person", *rules), f"{self.MERGE}; merged by a person\n")

    def test_review_required_needs_an_approval_at_once_for_a_person(self):
        self.pr(mergeStateStatus="BLOCKED", reviewDecision="REVIEW_REQUIRED")
        self.assertEqual(self.ready(), self.APPROVAL)
        self.assertEqual(len(self.polls()), 1)

    def test_one_blocked_poll_says_nothing_and_two_need_an_approval(self):
        self.pr(mergeStateStatus="BLOCKED")
        self.assertEqual(self.ready(), self.APPROVAL)
        self.assertEqual(len(self.polls()), 2)
        self.pr()
        self.pr("view-1.json", mergeStateStatus="BLOCKED")
        self.assertEqual(self.ready(), f"{self.MERGE}; merged by a person\n")
        self.assertEqual(len(self.polls()), 2)

    def test_auto_waits_the_merge_wait_before_asking_for_an_approval(self):
        self.pr(reviewDecision="REVIEW_REQUIRED")
        out, took = self.timed("auto", "--merge-wait", "0.02")
        self.assertEqual(out, self.APPROVAL)
        self.assertGreaterEqual(took, 1.2)

    def test_auto_merged_on_the_third_poll_prints_only_merged(self):
        self.pr("view-1.json")
        self.pr("view-2.json")
        self.pr(state="MERGED")
        self.assertEqual(self.ready("auto"), f"MERGED: {self.URL}\n")

    def test_auto_with_no_merge_says_so_after_the_merge_wait(self):
        out, took = self.timed("auto", "--merge-wait", "0.02")
        self.assertEqual(out, f"{self.MERGE}; nothing merged it in 0.02 min\n")
        self.assertGreaterEqual(took, 1.2)

    def test_auto_merge_on_and_blocked_stays_silent_until_the_merge_wait_is_over(self):
        self.pr(mergeStateStatus="BLOCKED", autoMergeRequest={"mergeMethod": "SQUASH"})
        out, took = self.timed("auto", "--merge-wait", "0.02")
        self.assertEqual(out, self.APPROVAL)
        self.assertGreaterEqual(took, 1.2)

    def test_every_other_verdict_reads_as_without_ready(self):
        self.put("rules.json", [required_rule("gate", "late")])  # `late` never reports
        green = [("gate", "pass")]
        cases = [({"state": "MERGED"}, green, f"MERGED: {self.URL}\n"),
                 ({"state": "CLOSED"}, green, f"CLOSED: {self.URL}\n"),
                 ({"mergeStateStatus": "DIRTY"}, green, f"CONFLICT: {self.URL}\n"),
                 ({"mergeStateStatus": "BEHIND"}, green, f"BEHIND: {self.URL}\n"),
                 ({"isDraft": True}, green, f"DRAFT: {self.URL}\n"),
                 ({}, [("gate", "fail")], "RED: gate\n")]
        for kw, checks, line in cases:
            with self.subTest(line=line):
                self.pr(**kw)
                self.checks(*checks)
                self.assertEqual(self.ready(), line)

    def test_review_lines_read_as_without_ready(self):
        self.put("rules.json", [required_rule("late")])
        self.put("reviews.json", [{"user": {"login": "ana"}, "state": "CHANGES_REQUESTED", "body": "",
                                   "submitted_at": "2026-12-15T10:00:00Z"}])
        self.assertEqual(self.ready(), "REVIEW: CHANGES_REQUESTED by ana\n")
        (self.tmp / "ack").write_text("2026-12-15T11:00:00Z")
        self.assertTrue(self.ready("person", "--ack", self.tmp / "ack", max_s="0.3")
                        .startswith("TIMEOUT: changes-requested by ana (before "))
        self.put("reviews.json", [])
        self.put("issue-comments.json", [{"user": {"login": "ana"}, "body": "rename", "updated_at": "2026-12-15T12:00:00Z"}])
        self.assertEqual(self.ready(), "COMMENTS: 1 new since the PR opened (ana 1)\n")

    def base_runs(self, conclusion, name="server"):
        self.put("base-main-runs.json", {"check_runs": [{"name": name, "status": "completed", "conclusion": conclusion}]})

    def test_a_required_check_red_on_the_base_too_is_blocked(self):
        self.put("rules.json", [required_rule("server")])
        self.checks(("server", "fail"))
        self.base_runs("failure")
        blocked = f"BLOCKED: {self.URL}; required checks fail on the base too: server\n"
        self.assertEqual(self.ready(), blocked)
        self.base_runs("success")
        self.assertEqual(self.ready(), "RED: server\n")
        self.put("base-main-runs.json", {"check_runs": []})  # unknown on the base
        self.assertEqual(self.ready(), "RED: server\n")
        (self.tmp / "known").write_text("server\n")
        self.assertEqual(self.ready("person", "--known-red", self.tmp / "known"), blocked)
        # an unreported required check does not hold BLOCKED back
        self.put("rules.json", [required_rule("server", "late")])
        self.assertEqual(self.ready("person", "--known-red", self.tmp / "known"), blocked)

    def test_a_base_failure_beside_a_new_red_or_not_required_is_not_blocked(self):
        self.put("rules.json", [required_rule("server")])
        self.checks(("server", "fail"), ("lint", "fail"))
        self.base_runs("failure")
        self.assertEqual(self.ready(), "RED: server, lint\n")
        self.put("rules.json", [required_rule("gate")])
        self.checks(("gate", "pass"), ("server", "fail"))
        self.assertEqual(self.ready(), "RED: server\n")
        (self.tmp / "known").write_text("server\n")
        self.assertEqual(self.ready("person", "--known-red", self.tmp / "known"),
                         f"{self.MERGE}; merged by a person\n")

    def test_a_behind_pr_red_on_the_base_is_blocked_not_behind(self):
        # without --ready this reads RED, which only BLOCKED replaces; a known-red one reads BEHIND either way
        self.put("rules.json", [required_rule("server")])
        self.checks(("server", "fail"))
        self.base_runs("failure")
        self.pr(mergeStateStatus="BEHIND")
        self.assertEqual(self.ready(), f"BLOCKED: {self.URL}; required checks fail on the base too: server\n")
        (self.tmp / "known").write_text("server\n")
        self.assertEqual(self.ready("person", "--known-red", self.tmp / "known"), f"BEHIND: {self.URL}\n")

    def known_server(self, *checks):
        self.put("rules.json", [required_rule("server")])
        self.checks(*checks)
        (self.tmp / "known").write_text("server\n")
        return "person", "--known-red", self.tmp / "known"

    def test_a_superseded_cancelled_entry_of_a_known_red_check_is_not_red(self):
        blocked = f"BLOCKED: {self.URL}; required checks fail on the base too: server\n"
        for buckets, line in ((("cancel", "pass"), f"{self.MERGE}; merged by a person\n"),
                              (("cancel",), blocked), (("cancel", "fail"), blocked)):
            with self.subTest(buckets=buckets):
                self.assertEqual(self.ready(*self.known_server(*(("server", b) for b in buckets))), line)

    def test_a_superseded_entry_does_not_count_for_another_red_check(self):
        args = self.known_server(("server", "cancel"), ("server", "pass"), ("lint", "fail"))
        self.base_runs("failure", "lint")
        self.assertEqual(self.ready(*args), "RED: lint\n")

    def test_a_superseded_entry_does_not_block_past_an_unreported_check(self):
        args = self.known_server(("server", "cancel"), ("server", "pass"))
        self.put("rules.json", [required_rule("server", "late")])
        self.assertEqual(self.ready(*args, max_s="0.3"), "TIMEOUT: pending late\n")

    def test_a_comment_wins_over_a_base_failure(self):
        self.put("rules.json", [required_rule("server")])
        self.checks(("server", "fail"))
        self.base_runs("failure")
        self.put("issue-comments.json", [{"user": {"login": "ana"}, "body": "why?", "updated_at": "2026-12-15T12:00:00Z"}])
        self.assertEqual(self.ready(), "COMMENTS: 1 new since the PR opened (ana 1)\n")

    def test_an_unreported_required_check_holds_ready_only(self):
        self.put("rules.json", [required_rule("gate")])
        self.checks(("lint", "pass"))
        self.assertEqual(self.ready(max_s="0.3"), "TIMEOUT: pending gate\n")
        self.checks(("lint", "fail"))
        self.assertEqual(self.ready(), "RED: lint\n")
        self.checks(("lint", "pass"))
        self.pr(mergeStateStatus="BEHIND")
        self.assertEqual(self.ready(), f"BEHIND: {self.URL}\n")
        self.assertFalse([c for c in self.calls() if "/protection" in c])
        self.pr()  # an ignored name is not waited on
        self.put("ignore.json", {"ignored_checks": ["gate"]})
        self.assertEqual(self.ready("person", "--rules", self.tmp / "ignore.json"), f"{self.MERGE}; merged by a person\n")

    def test_unread_reviews_or_a_silent_gh_say_nothing_of_ready(self):
        self.put("review-comments.err", "HTTP 502: Bad Gateway\n")
        out = self.ready(max_s="0.3")
        self.assertTrue(out.startswith("TIMEOUT: pending (reviews not read:"), out)
        (self.tmp / "review-comments.err").unlink()
        self.put("view.err", "HTTP 502: Bad Gateway\n")
        out = self.ready(max_s="0.3")
        self.assertNotIn("READY", out)

    def test_a_failed_poll_restarts_the_merge_wait_and_the_blocked_count(self):
        clock, out = [1000.0], io.StringIO()
        fb = {"cutoff": "x", "changes": [], "stale": [], "items": [], "listed": [], "until": "", "reviewers": []}
        green = [{"name": "gate", "bucket": "pass"}]

        def run(head, reads, **kw):
            clock[0] = 1000.0
            got = iter(reads)

            def feedback(*a, **k):
                if next(got, True):
                    return fb
                raise RuntimeError("HTTP 502")

            def sleep(s):
                clock[0] += s
            with mock.patch.object(tempo_ci.time, "time", lambda: clock[0]), mock.patch.object(tempo_ci.time, "sleep", sleep), \
                    mock.patch.object(tempo_ci, "pr_checks", lambda *a, **k: green), \
                    mock.patch.object(tempo_ci, "pr_view", lambda *a, **k: head), \
                    mock.patch.object(tempo_ci, "required_checks", lambda *a, **k: []), \
                    mock.patch.object(tempo_ci, "pr_feedback", feedback), contextlib.redirect_stdout(out):
                tempo_ci.watch(".", "7", 60, 3600, ready=True, **kw)
            return clock[0] - 1000.0
        # ready at 0 and 60, unread at 120: the two minutes count again from 180
        self.assertEqual(run(self.data(), [True, True, False], merge_wait=2), 300)
        # BLOCKED at 0, unread at 60: two BLOCKED polls in a row only at 180
        self.assertEqual(run(self.data(mergeStateStatus="BLOCKED"), [True, False], merged_by="person"), 180)

    def test_an_unknown_merge_state_says_nothing(self):
        self.pr("view-1.json", mergeStateStatus="UNKNOWN", mergeable="UNKNOWN")
        self.pr(mergeStateStatus="DIRTY")
        self.assertEqual(self.ready(), f"CONFLICT: {self.URL}\n")

    def test_green_max_is_ignored(self):
        out = self.ready("auto", "--green-max", "0.2", "--merge-wait", "0.02")
        self.assertEqual(out, f"{self.MERGE}; nothing merged it in 0.02 min\n")

    def test_auto_merge_is_asked_for_only_under_ready(self):
        self.ready()
        self.assertTrue(all(c.endswith(",autoMergeRequest") for c in self.polls()), self.calls())
        self.forget()
        self.ci("watch", "--poll", "0.1", "--max", "0.1")
        self.assertFalse([c for c in self.calls() if "autoMergeRequest" in c or "/rules/branches/" in c])

    def test_outcome(self):
        green = [{"name": "gate", "bucket": "pass"}]
        clean = {"url": "u", "mergeStateStatus": "CLEAN", "mergeable": "MERGEABLE", "reviewDecision": ""}
        blocked = {**clean, "mergeStateStatus": "BLOCKED"}
        said = lambda v, current=True: [{"login": "bot", "verdict": v, "current": current}]

        def out(head=clean, checks=green, states=(), by="auto", held=0, polls=0, red=(), overdue=False):
            return tempo_ci.outcome(head, checks, list(states), by, held, 10, polls, list(red), overdue, 30)
        self.assertEqual(out(), ("MERGING", ""))
        self.assertEqual(out(held=10), ("READY", "needs-merge u; nothing merged it in 10 min"))
        self.assertEqual(out(by="person"), ("READY", "needs-merge u; merged by a person"))
        self.assertEqual(out(states=said("suggestions")), ("READY", "needs-merge u; bot approved with suggestions"))
        self.assertEqual(out({**clean, "reviewDecision": "REVIEW_REQUIRED"}, by="person", states=said("suggestions")),
                         ("READY", "needs-approval u"))
        self.assertIsNone(out({**clean, "reviewDecision": "REVIEW_REQUIRED"}))
        self.assertIsNone(out(blocked, by="person", polls=1))
        self.assertEqual(out(blocked, polls=1), ("MERGING", ""))
        self.assertIsNone(out(blocked, polls=1, held=10))  # merge wait over, still one BLOCKED poll
        self.assertIsNone(out(blocked, polls=1, states=said("suggestions")))
        self.assertIsNone(out(blocked, polls=2))
        self.assertEqual(out(blocked, polls=2, held=10), ("READY", "needs-approval u"))
        self.assertEqual(out({**blocked, "autoMergeRequest": {}}, polls=2), None)
        self.assertEqual(out({**blocked, "autoMergeRequest": {"mergeMethod": "SQUASH"}}, polls=2), ("MERGING", ""))
        for key in ("mergeStateStatus", "mergeable"):
            self.assertIsNone(out({**clean, key: "UNKNOWN"}, red=["gate"], by="person"))
        self.assertEqual(out(red=["gate", "web"]), ("BLOCKED", "u; required checks fail on the base too: gate, web"))
        self.assertIsNone(out(checks=[]))
        self.assertIsNone(out(checks=[{"name": "gate", "bucket": "pending"}]))
        self.assertIsNone(out(states=said("blocked")))
        self.assertIsNone(out(states=said("approved", False)))
        self.assertEqual(out(states=said("", False), overdue=True),
                         ("BLOCKED", "u; bot has not answered since the last push (waited 30 min)"))

    def test_the_docstring_documents_ready_and_required(self):
        for text in ("--ready", "--merged-by", "--merge-wait", "READY: needs-merge", "READY: needs-approval",
                     "BLOCKED: <url>", "CODE-OWNER", "required --base", "REQUIRED: UNKNOWN"):
            with self.subTest(text=text):
                self.assertIn(text, tempo_ci.__doc__)


@unittest.skipIf(os.name == "nt", "the gh stub is a script with a shebang")
class Required(StubBase):
    """`required --base B --need NAME`: whether the branch itself requires the check."""
    DENIED = "gh: Must have admin rights to Repository. (HTTP 403)\n"

    def setUp(self):
        super().setUp()
        self.put("rules.json", [])
        self.put("protection.err", "gh: Branch not protected (HTTP 404)\n")

    def required(self, base="main", need="gate"):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "required", "--base", base, "--need", need,
                            "--repo", str(self.tmp)], capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def protect(self, **checks):
        (self.tmp / "protection.err").unlink(missing_ok=True)
        self.put("protection.json", {"required_status_checks": checks})

    def test_rules_or_protection_naming_the_check_is_yes_and_neither_is_no(self):
        self.assertEqual(self.required(), "REQUIRED: NO\n")
        self.put("rules.json", [required_rule("gate")])
        self.assertEqual(self.required(), "REQUIRED: YES\n")
        self.assertEqual(self.required(need="Gate"), "REQUIRED: NO\n")
        self.put("rules.json", [])
        for checks in ({"contexts": ["gate"]}, {"checks": [{"context": "gate"}]}):
            self.protect(**checks)
            self.assertEqual(self.required(), "REQUIRED: YES\n")
        self.protect(contexts=[], checks=[])
        self.assertEqual(self.required(), "REQUIRED: NO\n")

    def test_a_feature_base_is_read_on_its_own(self):
        self.put("rules.json", [required_rule("gate")])
        self.put("rules-feat-a%23b.json", [])
        self.assertEqual(self.required("feat/a#b"), "REQUIRED: NO\n")
        calls = (self.tmp / "calls.txt").read_text()
        self.assertIn("api repos/{owner}/{repo}/rules/branches/feat/a%23b --paginate", calls)
        self.assertIn("api repos/{owner}/{repo}/branches/feat/a%23b/protection", calls)

    def test_an_unread_source_is_unknown_unless_the_other_names_the_check(self):
        for err in (self.DENIED, "gh: Not Found (HTTP 404)\n", "error connecting to api.github.com\n"):
            self.put("protection.err", err)
            self.assertEqual(self.required(), "REQUIRED: UNKNOWN gh api repos/{owner}/{repo}/branches/main/protection: " + err)
        self.put("rules.json", [required_rule("gate")])
        self.assertEqual(self.required(), "REQUIRED: YES\n")
        self.put("rules.err", self.DENIED)
        self.protect(contexts=["gate"])
        self.assertEqual(self.required(), "REQUIRED: YES\n")
        self.protect(contexts=[])
        self.assertEqual(self.required(), "REQUIRED: UNKNOWN gh api repos/{owner}/{repo}/rules/branches/main: " + self.DENIED)


if __name__ == "__main__":
    unittest.main()


class Snapshot(StubBase):
    def snap(self, *args, code=0):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), "snapshot", *map(str, args)],
                           capture_output=True, text=True, env=self.env, timeout=60, cwd=self.tmp)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def test_one_look_per_pr_with_buckets_and_no_write(self):
        self.put("pr-7.json", {**PR, "mergeStateStatus": "BEHIND", "reviewDecision": "CHANGES_REQUESTED", "baseRefName": "main"})
        self.put("checks-7.json", [{"name": "lint", "bucket": "pass"}, {"name": "unit", "bucket": "fail"},
                                   {"name": "e2e", "bucket": "pending"}, {"name": "old", "bucket": "cancel"}])
        self.put("checks-7.exit", "1")
        self.put("pr-8.json", {**PR, "state": "MERGED", "url": "https://x/pull/8"})
        before = sorted(p.name for p in self.tmp.iterdir())
        snap = json.loads(self.snap("--pr", "7", "--pr", "8", "--json"))
        self.assertEqual((snap["asked"], snap["answered"]), (2, 2))
        e = snap["prs"]["7"]
        self.assertEqual((e["state"], e["mergeStateStatus"], e["reviewDecision"], e["error"]), ("OPEN", "BEHIND", "CHANGES_REQUESTED", None))
        self.assertEqual(e["checks"], {"pass": 1, "fail": 2, "pending": 1, "skipping": 0})
        self.assertEqual(e["red"], ["unit", "old"])
        self.assertEqual(snap["prs"]["8"]["state"], "MERGED")
        calls = (self.tmp / "calls.txt").read_text().splitlines()
        self.assertFalse([c for c in calls if c.startswith("pr checks 8")])  # a merged PR's checks are not read
        self.assertTrue(all(c.split()[:2] in (["pr", "view"], ["pr", "checks"])
                            or (c.startswith("api ") and "/rules/branches/" in c) for c in calls))  # reads only
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), sorted(before + ["calls.txt"]))
        text = self.snap("--pr", "7")
        self.assertIn("PR 7: OPEN  merge BEHIND  review CHANGES_REQUESTED  green 1  pending 1  red 2", text)
        self.assertTrue(text.rstrip().endswith("SNAPSHOT: asked 1  answered 1"))

    def test_snapshot_excuses_a_cancelled_check_that_is_not_required(self):
        self.put("pr.json", {**PR, "url": "https://github.com/o/r/pull/7", "baseRefName": "main"})
        self.put("checks.json", [{"name": "gate", "bucket": "pass"}, {"name": "web", "bucket": "cancel"}])
        entry = lambda: json.loads(self.snap("--pr", "7", "--json"))["prs"]["7"]
        e = entry()  # no required name known: still red
        self.assertEqual((e["checks"]["fail"], e["checks"]["skipping"], e["red"]), (1, 0, ["web"]))
        self.put("rules.json", [required_rule("gate")])
        e = entry()
        self.assertEqual((e["checks"]["fail"], e["checks"]["skipping"], e["red"]), (0, 1, []))
        self.assertIn("api repos/o/r/rules/branches/main --paginate", (self.tmp / "calls.txt").read_text())
        self.put("checks.json", [{"name": "web", "bucket": "cancel"}])  # the required check has not reported
        self.assertEqual(entry()["checks"], {"pass": 0, "fail": 0, "pending": 1, "skipping": 1})
        self.put("checks.json", [{"name": "gate", "bucket": "cancel"}, {"name": "web", "bucket": "cancel"},
                                 {"name": "web", "bucket": "pass"}])
        self.assertEqual(entry()["red"], ["gate"])

    def test_gh_that_does_not_answer_is_unverified(self):
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\necho 'HTTP 401: Bad credentials' >&2\nexit 1\n")
        snap = json.loads(self.snap("--pr", "7", "--pr", "9", "--json"))
        self.assertEqual((snap["asked"], snap["answered"]), (2, 0))
        self.assertIn("Bad credentials", snap["prs"]["7"]["error"])
        self.assertEqual(set(snap["prs"]["9"]), {"error"})
        self.assertIn("UNVERIFIED 7: gh pr view: HTTP 401: Bad credentials", self.snap("--pr", "7"))

    def test_repo_pairs_with_pr(self):
        self.snap("--pr", "7", "--pr", "8", "--repo", ".", "--repo", ".", "--repo", ".", code=1)


class Misreports(StubBase):
    """Bad arguments, errors that cannot heal, the review reads of a PR URL, and cancelled checks."""
    URL = "https://github.com/o/r/pull/7"
    GREEN = "green (every check passed; the PR is not merged yet)"

    def setUp(self):
        super().setUp()
        self.put("pr.json", {**PR, "url": self.URL, "baseRefName": "main"})
        self.checks(("gate", "pass"))

    def checks(self, *pairs):
        self.put("checks.json", [{"name": n, "bucket": b} for n, b in pairs])

    def raw(self, cmd, *more, pr="7", repo=None):
        extra = ["--out", str(self.tmp / "out.md")] if cmd == "collect" else []
        return subprocess.run([sys.executable, str(SCRIPTS / "tempo_ci.py"), cmd, *extra, *map(str, more), "--pr", pr,
                               "--repo", str(self.tmp) if repo is None else repo],
                              capture_output=True, text=True, env=self.env, timeout=60, cwd=self.tmp)

    def watch(self, *args, max_s="0.3"):
        return self.ci("watch", "--poll", "0.1", "--max", max_s, *args).strip()

    def calls(self, start=""):
        p = self.tmp / "calls.txt"
        return [c for c in (p.read_text().splitlines() if p.exists() else []) if c.startswith(start)]

    def forget(self):
        (self.tmp / "calls.txt").unlink(missing_ok=True)

    def test_a_repo_that_is_no_folder_stops_before_gh(self):
        for cmd in ("watch", "collect", "reviewers"):
            for repo in ("no-such/repo", "", str(self.tmp / "pr.json")):
                r = self.raw(cmd, repo=repo)
                self.assertEqual((r.returncode, r.stdout),
                                 (1, f"ERROR: --repo {repo} is not a folder; give the checkout's path\n"), cmd)
        self.assertEqual(self.calls(), [])

    def test_a_pr_argument_is_a_number_or_a_url(self):
        bad = ("feat/x", "", "#", "7a", "##7", "7\n", "\u0667", "o/r#7", "https://github.com/o/r/issues/7",
               "https://github.com/o/r/pull/7x", "github.com/o/r/pull/7")
        for cmd in ("watch", "collect", "reviewers"):
            for pr in bad:
                r = self.raw(cmd, pr=pr)
                self.assertEqual((r.returncode, r.stdout),
                                 (1, f"ERROR: --pr {pr} is not a number, #number or a pull request URL\n"), (cmd, pr))
        self.assertEqual(self.calls(), [])
        for pr in ("7", "#7", self.URL, self.URL + "/", self.URL + "/files?w=1#top", "http://ghe.example.com/o/r/pull/7"):
            r = self.raw("watch", "--poll", "0.1", "--max", "0.05", pr=pr)
            self.assertEqual((r.returncode, r.stdout), (0, f"TIMEOUT: {self.GREEN}\n"), pr)

    def test_a_pr_url_reads_the_reviews_of_its_own_repository(self):
        self.put("reviews.json", [{"user": {"login": "ana"}, "state": "CHANGES_REQUESTED", "body": "",
                                   "submitted_at": "2026-12-15T10:00:00Z"}])
        for host, more in (("github.com", ""), ("ghe.example.com", " --hostname ghe.example.com")):
            url = f"https://{host}/o/r/pull/7"
            self.put("pr.json", {**PR, "url": url})
            for pr in ("7", "#7", url):
                with self.subTest(host=host, pr=pr):
                    self.forget()
                    r = self.raw("watch", "--poll", "0.1", "--max", "1", pr=pr)
                    self.assertEqual(r.stdout, "REVIEW: CHANGES_REQUESTED by ana\n")
                    self.assertEqual(self.calls("api "), [f"api repos/o/r/{x} --paginate{more}" for x in
                                     ("pulls/7/reviews", "pulls/7/comments", "issues/7/comments")])

    def test_three_permanent_failures_end_the_watch(self):
        causes = (("checks", "fatal: not a git repository (or any of the parent directories): .git"),
                  ("checks", "GraphQL: Could not resolve to a PullRequest with the number of 7."),
                  ("checks", "HTTP 401: Bad credentials"), ("checks", "HTTP 404: Not Found"),
                  ("view", "HTTP 401: Bad credentials"))
        for read, cause in causes:
            with self.subTest(read=read, cause=cause):
                self.forget()
                self.put(f"{read}.err", cause + "\n")
                t = time.time()
                self.assertEqual(self.watch(max_s="60"), f"ERROR: gh pr {read}: {cause}")
                self.assertLess(time.time() - t, 30)
                self.assertEqual(len(self.calls("pr checks")), 3)
                (self.tmp / f"{read}.err").unlink()
        # the third failure on the window's last poll still names the cause
        self.put("checks.err", "HTTP 404: Not Found\n")
        out = self.ci("watch", "--poll", "0.5", "--max", "1.4").strip()
        self.assertEqual(out, "ERROR: gh pr checks: HTTP 404: Not Found")

    def test_one_network_blip_does_not_end_the_watch(self):
        for read in ("checks", "view"):
            self.forget()
            self.put(f"{read}.fail", "1")
            self.assertEqual(self.watch(max_s="1"), f"TIMEOUT: {self.GREEN}")
            self.assertGreater(len(self.calls("pr checks")), 1)
        for cause in ("HTTP 502: Bad Gateway", "HTTP 403: API rate limit exceeded", "error connecting to api.github.com",
                      "dial tcp: lookup api.github.com: Could not resolve host"):
            self.put("checks.err", cause + "\n")
            self.assertTrue(self.watch(max_s="0.6").startswith("ERROR: gh did not answer in the window: "), cause)

    def test_permanent_failures_count_only_in_a_row(self):
        gone, blip = RuntimeError("gh pr checks: HTTP 404: Not Found"), RuntimeError("gh pr checks: dial tcp: i/o timeout")
        green = [{"name": "a", "bucket": "pass"}]
        fb = {"cutoff": "x", "changes": [], "stale": [], "items": [], "listed": [], "until": "", "reviewers": []}
        slow = subprocess.TimeoutExpired("gh", 120)
        polls = [gone, gone, blip, gone, gone, green, gone, gone, slow, gone, gone, gone]
        reads = iter(polls)

        def next_of(it):
            x = next(it)
            if isinstance(x, BaseException):
                raise x
            return x
        clock, out = [1000.0], io.StringIO()

        def sleep(s):
            clock[0] += s
        head = {"state": "OPEN", "url": "u"}

        def run(checks, feedback):
            with mock.patch.object(tempo_ci.time, "time", lambda: clock[0]), mock.patch.object(tempo_ci.time, "sleep", sleep), \
                    mock.patch.object(tempo_ci, "pr_checks", checks), mock.patch.object(tempo_ci, "pr_view", lambda *a, **k: head), \
                    mock.patch.object(tempo_ci, "pr_feedback", feedback), contextlib.redirect_stdout(out):
                tempo_ci.watch(".", "7", 60, 3600)
        run(lambda *a, **k: next_of(reads), lambda *a, **k: fb)
        self.assertEqual(out.getvalue(), "ERROR: gh pr checks: HTTP 404: Not Found\n")
        self.assertEqual(clock[0], 1000.0 + 60 * (len(polls) - 1))
        # the review read counts with the others, and a network failure of it starts the count over
        reviews = iter([gone, gone, blip, gone, gone, fb, gone, gone, gone])
        clock[0], out = 1000.0, io.StringIO()
        run(lambda *a, **k: green, lambda *a, **k: next_of(reviews))
        self.assertEqual(out.getvalue(), "ERROR: gh pr checks: HTTP 404: Not Found\n")
        self.assertEqual(clock[0], 1000.0 + 60 * 8)

    def test_a_review_read_that_cannot_heal_ends_the_watch(self):
        self.put("review-comments.err", "gh: Not Found (HTTP 404)\n")
        t = time.time()
        out = self.watch(max_s="60")
        self.assertTrue(out.startswith("ERROR: ") and "HTTP 404" in out, out)
        self.assertLess(time.time() - t, 30)
        self.assertEqual(len(self.calls("pr checks")), 3)
        out = self.ci("watch", "--poll", "0.5", "--max", "0.6").strip()  # two polls only
        self.assertTrue(out.startswith("TIMEOUT: pending (reviews not read: "), out)

    def test_a_cancelled_check_with_a_passing_twin_is_green(self):
        self.checks(("ci-gate", "pass"), ("ci-gate", "cancel"))
        for more in ((), ("--require", "ci-gate")):
            self.assertEqual(self.watch(*more), f"TIMEOUT: {self.GREEN}", more)

    def test_a_cancelled_check_that_is_not_required_is_green_and_named(self):
        self.checks(("gate", "pass"), ("web", "cancel"), ("web", "cancel"), ("ios", "cancel"))
        self.assertEqual(self.watch("--require", "gate"), f"TIMEOUT: {self.GREEN}; cancelled, not required: web, ios")

    def test_required_names_come_from_the_branch_rules_once(self):
        self.put("rules.json", [{"type": "deletion"}, required_rule("gate")])
        self.checks(("gate", "pass"), ("web", "cancel"))
        self.assertEqual(self.watch(max_s="0.6"), f"TIMEOUT: {self.GREEN}; cancelled, not required: web")
        self.assertGreater(len(self.calls("pr checks")), 1)
        self.assertEqual(self.calls("api repos/o/r/rules/"), ["api repos/o/r/rules/branches/main --paginate"])
        self.assertNotIn("--required", "\n".join(self.calls()))
        # another host, and a base with a slash
        self.forget()
        self.put("pr.json", {**PR, "url": "https://ghe.example.com/o/r/pull/7", "baseRefName": "release/1.0"})
        self.watch()
        self.assertEqual(self.calls("api repos/o/r/rules/"),
                         ["api repos/o/r/rules/branches/release/1.0 --paginate --hostname ghe.example.com"])
        # nothing cancelled: the rules are not read
        self.forget()
        self.checks(("gate", "pass"))
        self.watch()
        self.assertEqual([c for c in self.calls() if "rules/branches" in c], [])

    def test_a_required_or_unknown_cancelled_check_stays_red(self):
        self.checks(("gate", "cancel"))
        self.assertEqual(self.watch("--require", "gate", max_s="1"), "RED: gate")
        self.checks(("web", "cancel"))
        self.assertEqual(self.watch(max_s="1"), "RED: web")  # no rules, no --require
        self.put("rules.err", "gh: Not Found (HTTP 404)\n")
        self.assertEqual(self.watch(max_s="1"), "RED: web")
        (self.tmp / "rules.err").unlink()
        self.put("rules.json", [required_rule("web")])
        self.assertEqual(self.watch("--require", "gate", max_s="1").splitlines()[-1], "TIMEOUT: pending gate; red so far: web")
        self.checks(("gate", "pass"), ("web", "cancel"))
        self.assertEqual(self.watch(max_s="1"), "RED: web")
        self.checks(("gate", "pass"), ("web", "fail"))
        self.assertEqual(self.watch("--require", "gate", max_s="1"), "RED: web")

    def test_a_failed_rules_read_leaves_the_required_flag_names(self):
        self.put("rules.err", "gh: Server Error (HTTP 502)\n")
        self.checks(("gate", "pass"), ("web", "cancel"))
        self.assertEqual(self.watch("--require", "gate", max_s="0.5"), f"TIMEOUT: {self.GREEN}; cancelled, not required: web")
        self.assertGreater(len([c for c in self.calls() if "rules/branches" in c]), 1)

    def test_an_unreported_required_check_is_pending_when_a_cancel_is_excused(self):
        self.put("rules.json", [required_rule("gate"), required_rule("gate", "slow")])
        self.put("rules-file.json", {"ignored_checks": ["slow"]})
        rules = ("--rules", self.tmp / "rules-file.json")
        self.checks(("web", "cancel"))
        self.assertEqual(self.watch(*rules), "TIMEOUT: pending gate")
        self.checks(("web", "cancel"), ("unit", "fail"))
        self.assertEqual(self.watch(*rules), "RED: unit")
