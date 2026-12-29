"""What is new on a ticket since the task read it, and the QA summary on the card (#272), against a stub gh and atl.py."""
import json
import os
import sys
import unittest
from pathlib import Path

import test_config as tc
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

GH = """#!/usr/bin/env python3
import os, pathlib, sys
d, a = pathlib.Path(os.environ["STUB"]), sys.argv[1:]
if (d / "fail").exists(): sys.exit("HTTP 401: Bad credentials")
if a[:1] == ["api"] and a[1].endswith("/issues/215"): print((d / "issue.json").read_text())
elif a[:1] == ["api"] and a[1].endswith("/issues/215/comments"): print((d / "comments.json").read_text())
elif a == ["issue", "view", "215"]: print("title: Export\\n--\\nShip it")
elif a == ["issue", "view", "215", "--comments"]:
    if (d / "no-comments").exists(): sys.exit("HTTP 502")
    print("author: ana\\n--\\nAlso XLSX")
elif a[:3] == ["issue", "comment", "215"]:
    with open(d / "posted.txt", "a") as f: f.write(pathlib.Path(a[a.index("--body-file") + 1]).read_text())
    if (d / "late-502").exists(): sys.exit("HTTP 502")
    print("https://github.com/o/r/issues/215#issuecomment-99")
else: sys.exit("gh: unexpected " + " ".join(a))
"""


@unittest.skipIf(tc.SKIP, tc.SKIP)
@unittest.skipIf(os.name == "nt", "the gh stub is a script with a shebang")
class TicketNews(unittest.TestCase):
    write = tc.Config.write
    cfg = tc.Config.cfg

    def setUp(self):
        tc.Config.setUp(self)
        state_seed.use(self, self.tmp / "cache")  # the store the commands of this test use
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "gh").write_text(GH)
        (self.tmp / "bin" / "gh").chmod(0o755)
        self.env = {**self.env, "STUB": str(self.tmp), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{self.env['PATH']}"}
        self.task = self.repo / ".tempo" / "215"
        self.task.mkdir()
        self.trackers("sync: {pr: In review}")
        self.issue("Ship the export.\n- [ ] CSV", [("1", "ana", "2020-01-01T10:00:00Z", "old one")])

    def trackers(self, sync):
        self.write(tc.OLD.split("task:")[0] + tc.TRACKERS.replace("sync: {pr: In review}", sync))

    def issue(self, body, comments):
        (self.tmp / "issue.json").write_text(json.dumps({"body": body}))
        (self.tmp / "comments.json").write_text(json.dumps([
            {"id": int(i), "user": {"login": u}, "created_at": "2020-01-01T10:00:00Z", "updated_at": t, "body": b,
             "html_url": f"https://u/{i}"} for i, u, t, b in comments]))

    def news(self, *args, code=0, key="215"):
        return self.cfg("ticket-news", key, "--task", self.task, *args, code=code)

    def test_only_what_came_after_the_snapshot_is_news_and_an_ack_settles_it(self):
        self.assertIn("SNAPSHOT: ", self.news("--start"))
        self.assertIn("SNAPSHOT: PRESENT", self.news("--start"))
        self.assertRegex(self.news(), r"^TICKET-NEWS: NONE since \S+Z\n$")
        self.issue("Ship the export.\n- [ ] XLSX", [("1", "ana", "2020-01-01T10:00:00Z", "old one"), ("2", "ana", "2999-01-01T10:00:00Z", "Use ; as the delimiter"),
                                                   ("3", "me", "2999-01-01T10:00:00Z", "<!-- agent-reply -->\nour own")])
        out = self.news()
        self.assertIn("TICKET-NEWS: 2 since", out)
        self.assertIn("DESCRIPTION: changed", out)
        self.assertIn("-- [ ] CSV\n+- [ ] XLSX", out)
        self.assertIn("--- ana @ 2999-01-01T10:00:00Z https://u/2\nUse ; as the delimiter", out)
        self.assertNotIn("old one", out)
        self.assertNotIn("our own", out)
        self.assertEqual(self.news(), out)  # unread until acked
        self.assertIn("ACKED", self.news("--ack"))
        self.assertNotIn("DESCRIPTION", self.news())
        self.news("--ack", code=0)
        self.assertIn("FAILED nothing to ack", self.news("--ack", code=1))

    def test_a_task_with_no_snapshot_uses_its_start_time(self):
        state_seed.seed_task(self.task.parent, self.task.name, {"started": "2019-12-31 10:00"})
        out = self.news()
        self.assertIn("old one", out)
        self.assertIn("DESCRIPTION: not compared", out)

    def test_a_task_whose_state_is_not_imported_is_said_and_nothing_is_imported(self):
        (self.task / "state.json").write_text('{"task": "215", "flow": "BUG", "started": "2019-12-31 10:00"}')
        self.assertRegex(self.news(code=4), r"^NOT IMPORTED: .*db import-files\n$")
        self.assertTrue((self.task / "state.json").is_file())

    def test_a_folder_that_is_no_task_is_named_and_no_state_file(self):
        out = self.news(code=2)
        self.assertIn("TICKET-NEWS: FAILED 215: ", out)
        self.assertIn(f"{self.task} is not a task", out)
        self.assertNotIn("state.json", out)

    def test_an_unreadable_tracker_is_said_and_never_reads_as_no_news(self):
        self.news("--start")
        (self.tmp / "fail").write_text("")
        self.assertIn("TICKET-NEWS: FAILED 215: HTTP 401", self.news(code=2))
        self.assertIn("matches no tracker", self.news(key="nope", code=2))

    def test_the_qa_summary_is_posted_only_when_the_tracker_opts_in_and_once(self):
        body = self.task / "card.md"
        body.write_text("QA passed.\n")
        post = lambda: self.cfg("ticket-comment", "215", "--task", self.task, "--body-file", body)
        self.assertIn("TICKET-COMMENT: OFF", post())
        self.assertFalse((self.tmp / "posted.txt").exists())
        self.trackers("sync: {pr: In review, qa_comment: true}")
        self.news("--start")
        self.assertEqual(post(), "TICKET-COMMENT: POSTED https://github.com/o/r/issues/215#issuecomment-99\n")
        self.assertIn("ALREADY", post())
        self.assertRegex((self.tmp / "posted.txt").read_text(), r"^<!-- qa-card \w{16} -->\nQA passed\.\n$")
        self.issue("Ship the export.\n- [ ] CSV", [("99", "me", "2999-01-01T10:00:00Z", "QA passed.")])
        self.assertIn("NONE", self.news())  # our own post is no news
        body.write_text("QA passed again.\n")
        (self.tmp / "fail").write_text("")
        self.assertIn("WARN: commenting on 215 failed: HTTP 401", post())

    def test_a_post_that_landed_but_reported_a_failure_is_not_repeated(self):
        self.trackers("sync: {qa_comment: true}")
        (self.task / "card.md").write_text("QA passed.\n")
        (self.tmp / "late-502").write_text("")
        post = lambda: self.cfg("ticket-comment", "215", "--task", self.task, "--body-file", self.task / "card.md")
        self.assertIn("WARN", post())
        self.issue("x", [("99", "me", "2999-01-01T10:00:00Z", (self.tmp / "posted.txt").read_text())])
        self.assertIn("ALREADY https://u/99", post())
        self.assertEqual((self.tmp / "posted.txt").read_text().count("QA passed."), 1)

    def test_an_older_stamp_than_the_snapshot_is_still_news(self):
        self.news("--start")
        self.issue("Ship the export.\n- [ ] CSV", [("1", "ana", "2020-01-01T10:00:00Z", "old one"), ("2", "ana", "2020-01-02T10:00:00Z", "clock skew")])
        self.assertIn("clock skew", self.news())
        self.assertNotIn("old one", self.news())

    def test_reading_a_github_ticket_includes_its_comments(self):
        self.assertEqual(self.cfg("ticket", "215"), "title: Export\n--\nShip it\n\n## Comments\nauthor: ana\n--\nAlso XLSX\n")
        (self.tmp / "no-comments").write_text("")
        self.assertIn("COMMENTS: not read (", self.cfg("ticket", "215"))

    def test_jira_goes_through_atl(self):
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.2.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True)
        (d / "atl.py").write_text(
            "import json, pathlib, sys\na = sys.argv[1:]\n"
            "if a[1] == 'get' and '--json' in a: print(json.dumps({'fields': {'description': 'd', 'comment': {'comments': [{'id': '7', 'author': "
            "{'displayName': 'Ana'}, 'created': '2999-01-01T10:00:00.000-0300', 'body': 'new rule'}] if (pathlib.Path(__file__).parent / 'new').exists() else []}}}))\n"
            "elif a[1] == 'comment': print(f'commented on {a[2]} (id 7)  https://j/browse/{a[2]}?focusedCommentId=7  [x]')\n")
        self.news("--start", key="POD-3")
        (d / "new").write_text("")
        self.assertIn("--- Ana @ 2999-01-01T13:00:00Z\nnew rule", self.news(key="POD-3"))
        self.write((self.repo / ".tempo" / "config.yaml").read_text().replace("start: In Progress}", "start: In Progress, qa_comment: true}"))
        (self.task / "card.md").write_text("ok")
        self.assertEqual(self.cfg("ticket-comment", "POD-3", "--task", self.task, "--body-file", self.task / "card.md"),
                         "TICKET-COMMENT: POSTED https://j/browse/POD-3?focusedCommentId=7\n")
        self.assertIn("NONE", self.news(key="POD-3"))

    def test_ci_rules_writes_what_the_watch_reads(self):
        self.write(tc.OLD.replace("  draft: false", "  draft: false\n  required_checks: [a]\n  ignored_checks: ['web (chrome)', a]\n"
                                  "  reviewers: [{login: 'bot[bot]', blocked: [Blocked]}]"))
        out = self.task / "ci" / "rules.json"
        self.assertIn("reviewers 1  ignored 2", self.cfg("ci-rules", "--out", out))
        self.assertEqual(json.loads(out.read_text()), {"ignored_checks": ["web (chrome)", "a"], "reviewer_wait_minutes": 30,
                                                       "required_checks": ["a"], "reviewers": [{"login": "bot[bot]", "blocked": ["Blocked"]}], "open_findings": "block"})
        self.assertIn("both name a", self.cfg("check"))
        self.write(tc.OLD.replace("  draft: false", "  draft: false\n  reviewers: [{login: bot, blocks: [x]}]"))
        self.assertIn("pr.reviewers.0", self.cfg("check", code=1))


if __name__ == "__main__":
    unittest.main()
