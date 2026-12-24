"""Tests for tempo_stack.py (status, link and merge on GitHub stacks of pull requests) against a stub gh.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
SCRIPT = SCRIPTS / "tempo_stack.py"
sys.path.insert(0, str(SCRIPTS))

# The stub is stateful: $STUB/state.json holds
#   prs        by number, the fields of `pulls/N`
#   stacks     {number, open, base: {ref}, pull_requests: [numbers into prs, bottom to top]}
#   next_stack, stacks_off, repo_missing, locked (PR numbers an unstack leaves in place)
#   compare    by "<a>...<b>", default "ahead"
#   merge      the results the polls of merge request "u-1" give in turn; the last one repeats
#   faults     a queue of {"match": "<METHOD> <path part, or the path's end when it ends in $>", "status": code or null (a lost reply), "apply": bool,
#              "skip": matches to let through first, "body", "stderr", "exit", "sleep", "drop": stack to delete,
#              "merge": PR to merge, "push": PR whose head moves to 999..., both before the call applies;
#              "link": PRs another writer puts into stack 9, "top": PR added on the newest stack}; with no status,
#              stderr or exit the call is then answered as usual
# It applies create, add and unstack to state.json and logs each argv, as a JSON line, to $STUB/calls.txt.
GH = r"""#!/usr/bin/env python3
import json, os, pathlib, re, sys, time
d, a = pathlib.Path(os.environ["STUB"]), sys.argv[1:]
with open(d / "calls.txt", "a") as f:
    f.write(json.dumps(a) + "\n")
S = json.loads((d / "state.json").read_text())
method, path, fields, i = None, None, [], 1
while i < len(a):
    if a[i] in ("-H", "--hostname"): i += 2
    elif a[i] == "-X": method = a[i + 1]; i += 2
    elif a[i] in ("-f", "-F"): fields.append(a[i + 1].split("=", 1)); i += 2
    else: path = a[i]; i += 1
method = method or ("POST" if fields else "GET")
numbers = [int(v) for k, v in fields if k == "pull_requests[]"]

def save():
    (d / "state.json").write_text(json.dumps(S))

def reply(body=None):
    if body is not None:
        sys.stdout.write(json.dumps(body))
    sys.exit(0)

def fail(status, message="Not Found", body=None):
    sys.stdout.write(json.dumps({"message": message} if body is None else body))
    sys.stderr.write("gh: %s (HTTP %d)\n" % (message, status))
    sys.exit(1)

def entry(n):
    p = S["prs"][str(n)]
    return {k: p.get(k) for k in ("number", "state", "draft", "merged_at", "head")}

def shown(s):
    return dict(s, pull_requests=[entry(n) for n in s["pull_requests"]])

def stack(n):
    return next((s for s in S["stacks"] if s["number"] == n), None)

def operate():
    if method == "POST" and path.endswith("/stacks"):
        taken = [n for n in numbers for s in S["stacks"] if n in s["pull_requests"]]
        if taken:
            return lambda: fail(422, "Pull request #%d is already part of a stack" % taken[0])
        s = {"number": S["next_stack"], "open": True, "base": {"ref": S["prs"][str(numbers[0])]["base"]["ref"]},
             "pull_requests": numbers}
        S["next_stack"] += 1
        S["stacks"].append(s)
        return lambda: reply(shown(s))
    m = re.search(r"/stacks/(\d+)/(add|unstack)$", path)
    if method == "POST" and m:
        s = stack(int(m.group(1)))
        if s is None:
            return lambda: fail(404)
        if m.group(2) == "add":
            s["pull_requests"] += numbers
            return lambda: reply(shown(s))
        left = [n for n in s["pull_requests"] if S["prs"][str(n)]["merged_at"] or n in S.get("locked", [])]
        if not left:
            S["stacks"].remove(s)
            return lambda: reply()
        s["pull_requests"] = left
        return lambda: reply(shown(s))
    if method == "PUT" and path.endswith("/merge-async"):
        return lambda: reply({"status": "pending", "details": {"message": "Merge request enqueued.", "uuid": "u-1"}})
    return lambda: fail(404)

for k, f in enumerate(S.get("faults", [])):
    m, part = f["match"].split(" ", 1)
    if m != method or not (path.endswith(part[:-1]) if part.endswith("$") else part in path):
        continue
    if f.get("skip", 0) > 0:
        f["skip"] -= 1
        save()
        break
    del S["faults"][k]
    if "merge" in f:
        S["prs"][str(f["merge"])].update(state="closed", merged_at="2026-01-01T00:00:00Z")
    if "push" in f:
        S["prs"][str(f["push"])]["head"]["sha"] = "9" * 40
    if f.get("apply"):
        operate()
    if "drop" in f:
        S["stacks"] = [s for s in S["stacks"] if s["number"] != f["drop"]]
    if "top" in f:
        S["stacks"][-1]["pull_requests"].append(f["top"])
    if "link" in f:
        S["stacks"].append({"number": 9, "open": True, "base": {"ref": "main"}, "pull_requests": f["link"]})
    save()
    if not {"status", "stderr", "exit"} & set(f):
        break
    if f.get("sleep"):
        time.sleep(f["sleep"])
    if "stderr" in f or "exit" in f:
        sys.stderr.write(f.get("stderr", ""))
        sys.exit(f.get("exit", 1))
    status = f.get("status")
    if status is None:
        sys.stderr.write("dial tcp: i/o timeout\n")
        sys.exit(1)
    if status < 300:
        reply(f.get("body"))
    fail(status, f.get("message", "Refused"), f.get("body"))

if S.get("stacks_off") and "/stacks" in path:
    fail(404)
if method == "GET":
    if re.fullmatch(r"repos/[^/]+/[^/]+", path):
        fail(404) if S.get("repo_missing") else reply({"full_name": "octo/demo"})
    if S.get("repo_missing"):
        fail(404)
    m = re.search(r"/pulls/(\d+)$", path)
    if m:
        p = S["prs"].get(m.group(1))
        reply(p) if p else fail(404)
    m = re.search(r"/stacks\?pull_request=(\d+)$", path)
    if m:
        reply([shown(s) for s in S["stacks"] if int(m.group(1)) in s["pull_requests"]])
    m = re.search(r"/compare/(.+)$", path)
    if m:
        reply({"status": S.get("compare", {}).get(m.group(1), "ahead")})
    m = re.search(r"/merge-async/([^/]+)$", path)
    if m:
        if m.group(1) != "u-1":
            fail(404)
        out = S["merge"][0]
        if len(S["merge"]) > 1:
            S["merge"].pop(0)
            save()
        reply(out)
    fail(404)
done = operate()
save()
done()
"""


def sha(n):
    return (str(n) * 40)[:40]


def pr(n, base, **over):
    return {"number": n, "state": "open", "draft": False, "merged_at": None,
            "html_url": f"https://github.com/octo/demo/pull/{n}",
            "head": {"ref": f"pr-{n}", "sha": sha(n), "repo": {"full_name": "octo/demo"}},
            "base": {"ref": base, "repo": {"full_name": "octo/demo"}}, **over}


def result(status, **details):
    return {"status": status, "details": details}


MERGED = result("merged", message="Pull request was merged.", sha="f" * 40)
PENDING = result("pending", message="Merge request is in progress.", uuid="u-1")
MERGED_AT = "2026-01-01T00:00:00Z"


def state():
    """101 to 104 chained on main, 105 alone on main; no stack yet."""
    return {"prs": {str(n): pr(n, "main" if n in (101, 105) else f"pr-{n - 1}") for n in range(101, 106)},
            "stacks": [], "next_stack": 7, "stacks_off": False, "compare": {}, "merge": [MERGED], "faults": []}


@unittest.skipIf(os.name == "nt", "the gh stub is a script with a shebang")
class StubBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-stack-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "gh").write_text(GH)
        (self.tmp / "bin" / "gh").chmod(0o755)
        self.env = {**os.environ, "TEMPO_NOTIFY": "0", "STUB": str(self.tmp),
                    "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        self.state = state()
        self.save()

    def save(self):
        (self.tmp / "state.json").write_text(json.dumps(self.state))

    def set(self, **over):
        self.state = json.loads((self.tmp / "state.json").read_text())
        self.state.update(over)
        self.save()

    def change(self, n, **over):
        self.state["prs"][str(n)].update(over)
        self.save()

    def stacked(self, *numbers, number=None):
        number = number or 1 + len(self.state["stacks"])
        self.state["stacks"].append({"number": number, "open": True, "base": {"ref": "main"},
                                     "pull_requests": list(numbers)})
        self.save()

    def stacks(self):
        return {s["number"]: s["pull_requests"] for s in json.loads((self.tmp / "state.json").read_text())["stacks"]}

    def run_script(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                              env=self.env, timeout=60)

    def stack(self, command, *args, code=0):
        extra = ["--repo", str(self.tmp)] + ([] if command == "status" else ["--poll", "0.1"])
        r = self.run_script(command, *args, *extra)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def link(self, prs, code=0):
        return self.stack("link", "--prs", prs, code=code)

    def merge(self, n=102, *args, code=0, head=None):
        return self.stack("merge", "--pr", n, "--head", head or sha(n), *args, code=code)

    def calls(self):
        p = self.tmp / "calls.txt"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def writes(self):
        return [c for c in self.calls() if {"-f", "-F"} & set(c) or "POST" in c or "PUT" in c]

    def sent(self, part):
        return [c for c in self.writes() if any(x.endswith(part) for x in c)]


class Status(StubBase):
    def test_status_prints_stack_bottom_to_top(self):
        self.stacked(101, 102, number=3)
        self.change(101, state="closed", merged_at=MERGED_AT)
        self.change(102, draft=True)
        self.assertEqual(self.stack("status", "--pr", 102),
                         "STACK: 3  BASE: main  OPEN: yes\n"
                         f"PR: #101  STATE: merged  DRAFT: no  HEAD: pr-101@{sha(101)}\n"
                         f"PR: #102  STATE: open  DRAFT: yes  HEAD: pr-102@{sha(102)}\n")
        self.assertEqual(self.writes(), [])

    def test_status_takes_hash_number_and_url(self):
        self.stacked(101, 102)
        for value in ("#102", "https://github.com/octo/demo/pull/102/files"):
            self.assertIn("STACK: 1", self.stack("status", "--pr", value))
        self.assertIn("repos/octo/demo/pulls/102", self.calls()[-2])

    def test_url_on_another_host_is_asked_there(self):
        self.change(102, html_url="https://ghe.example/octo/demo/pull/102")
        self.stack("status", "--pr", "https://ghe.example/octo/demo/pull/102")
        for call in self.calls():
            self.assertEqual(call[call.index("--hostname") + 1], "ghe.example")

    def test_the_open_stack_wins(self):
        self.stacked(101, 102, number=3)
        self.state["stacks"][0]["open"] = False
        self.stacked(102, 103, number=4)
        self.assertIn("STACK: 4 ", self.stack("status", "--pr", 102))

    def test_status_json(self):
        self.stacked(101, 102, number=3)
        out = json.loads(self.stack("status", "--pr", 102, "--json"))
        self.assertEqual((out["stack"], out["base"], out["open"]), (3, "main", True))
        self.assertEqual(out["pull_requests"][0], {"number": 101, "state": "open", "draft": False, "merged_at": None,
                                                   "head": {"ref": "pr-101", "sha": sha(101)}})
        self.assertEqual(json.loads(self.stack("status", "--pr", 105, "--json")), {"stack": None})

    def test_status_none(self):
        self.assertEqual(self.stack("status", "--pr", 105), "STACK: NONE\n")

    def test_stacks_off_in_every_command(self):
        self.set(stacks_off=True)
        for out in (self.stack("status", "--pr", 102, code=9), self.stack("status", "--pr", 102, "--json", code=9),
                    self.link("101,102", code=9), self.merge(code=9)):
            self.assertRegex(out, r"^STACK: OFF .+\n$")
        self.assertEqual(self.writes(), [])

    def test_write_404_then_stacks_off(self):
        self.set(faults=[{"match": "POST /stacks$", "status": 404},
                         {"match": "GET /stacks?", "status": 404, "skip": 2}])
        self.assertIn("STACK: OFF ", self.link("101,102", code=9))
        self.assertEqual(len(self.writes()), 1)

    def test_missing_pr_repo_and_rights_are_not_off(self):
        out = self.stack("status", "--pr", 999999, code=1)
        self.assertRegex(out, r"^ERROR: no pull request #999999 ")
        self.set(repo_missing=True)
        for out in (self.stack("status", "--pr", 102, code=1), self.link("101,102", code=1), self.merge(code=1)):
            self.assertRegex(out, r"^ERROR: .*not there, or no read access")
        self.set(repo_missing=False)
        for status, message in ((401, "Bad credentials"), (403, "Resource not accessible")):
            for match in ("GET /pulls/102", "GET /stacks?"):
                self.set(faults=[{"match": match, "status": status, "message": message}])
                out = self.stack("status", "--pr", 102, code=1)
                self.assertEqual(out, f"ERROR: gh: {message} (HTTP {status})\n")

    def test_stacks_404_with_the_repository_gone(self):
        self.set(faults=[{"match": "GET /stacks?", "status": 404}, {"match": "GET repos/octo/demo", "status": 404}])
        self.assertRegex(self.stack("status", "--pr", 102, code=1), "not there, or no read access")

    def test_read_failure_is_error_not_none(self):
        for match in ("GET /pulls/102", "GET /stacks?"):
            for status in (409, 429, None, 502):
                for command in (("status",), ("merge",), ("link",)):
                    self.set(faults=[{"match": match, "status": status}])
                    out = (self.stack("status", "--pr", 102, code=1) if command == ("status",)
                           else self.merge(code=1) if command == ("merge",) else self.link("101,102", code=1))
                    self.assertRegex(out, r"^ERROR: ", f"{match} {status} {command}")
        self.assertEqual(self.writes(), [])

    def test_local_failure_and_no_folder(self):
        self.set(faults=[{"match": "GET /pulls/102", "exit": 4, "stderr": "To get started, run: gh auth login\n"}])
        self.assertRegex(self.stack("status", "--pr", 102, code=1), "^ERROR: .*gh auth login")
        r = self.run_script("status", "--pr", 102, "--repo", self.tmp / "nowhere")
        self.assertEqual((r.returncode, r.stdout.split()[0]), (1, "ERROR:"), r.stdout + r.stderr)


class Link(StubBase):
    def test_link_two(self):
        self.assertEqual(self.link("101,102"), "LINKED: stack 7  PRS: #101 #102\n")
        (post,) = self.writes()
        self.assertIn("repos/octo/demo/stacks", post)
        self.assertEqual([post[i + 1] for i, x in enumerate(post) if x == "-F"],
                         ["pull_requests[]=101", "pull_requests[]=102"])

    def test_link_adds_third(self):
        self.link("101,102")
        self.assertEqual(self.link("101,102,103"),
                         "ADDED: #103 to stack 7\nLINKED: stack 7  PRS: #101 #102 #103\n")
        (add,) = self.sent("/stacks/7/add")
        self.assertEqual([x for x in add if x.startswith("pull_requests")], ["pull_requests[]=103"])

    def test_link_adds_on_partly_merged_stack(self):
        self.stacked(101, 102)
        self.change(101, state="closed", merged_at=MERGED_AT)
        self.assertEqual(self.link("102,103"), "ADDED: #103 to stack 1\nLINKED: stack 1  PRS: #102 #103\n")

    def test_link_second_run_writes_nothing(self):
        self.link("101,102")
        self.assertEqual(self.link("#101, 102"), "UNCHANGED: stack 7 already holds #101 #102\n")
        self.assertEqual(len(self.writes()), 1)

    def test_link_refuses_wrong_base(self):
        out = self.link("101,103", code=3)
        self.assertRegex(out, r"^REFUSED: .*#103.*#101")
        self.assertEqual(self.writes(), [])

    def test_link_refuses_closed_and_fork(self):
        self.change(102, state="closed")
        self.assertRegex(self.link("101,102", code=3), r"^REFUSED: #102 is not open")
        self.change(102, state="open")
        for repo in ({"full_name": "someone/demo"}, None):
            self.change(102, head={"ref": "pr-102", "sha": sha(102), "repo": repo})
            self.assertRegex(self.link("101,102", code=3), r"^REFUSED: #102 .*head")
        out = self.stack("link", "--prs",
                         "https://github.com/octo/demo/pull/101,https://github.com/octo/other/pull/101", code=3)
        self.assertRegex(out, r"^REFUSED: .*octo/demo/pull/101.*octo/other/pull/101")
        self.assertEqual(self.writes(), [])

    def test_link_accepts_draft(self):
        self.change(102, draft=True)
        self.assertIn("LINKED:", self.link("101,102"))

    def test_link_usage(self):
        for prs in ("101", "", "101,101", "101,#101", "101,https://github.com/octo/demo/pull/101", "101,abc",
                    ",".join(str(n) for n in range(1, 102))):
            self.link(prs, code=2)
        self.assertEqual(self.calls(), [])

    def test_link_reorders(self):
        self.stacked(102, 101)
        self.assertEqual(self.link("101,102"), "UNSTACKED: stack 1\nLINKED: stack 7  PRS: #101 #102\n")
        self.assertEqual(self.stacks(), {7: [101, 102]})

    def test_link_merges_two_stacks(self):
        self.stacked(101, 102)
        self.stacked(103, 104)
        self.assertEqual(self.link("101,102,103,104"),
                         "UNSTACKED: stack 1\nUNSTACKED: stack 2\nLINKED: stack 7  PRS: #101 #102 #103 #104\n")

    def test_link_refuses_drop_out(self):
        self.stacked(101, 102, 103)
        self.assertRegex(self.link("101,102", code=3), r"^REFUSED: .*#103")
        self.change(103, state="closed")  # closed without a merge still counts
        self.assertRegex(self.link("101,102", code=3), r"^REFUSED: .*#103")
        self.assertEqual(self.writes(), [])

    def test_link_refuses_reorder_of_partly_merged(self):
        self.stacked(101, 102, 103)
        self.change(101, state="closed", merged_at=MERGED_AT)
        self.change(103, base={"ref": "main", "repo": {"full_name": "octo/demo"}})
        self.change(102, base={"ref": "pr-103", "repo": {"full_name": "octo/demo"}})
        self.assertRegex(self.link("103,102", code=3), r"^REFUSED: .*#101")
        self.assertEqual(self.writes(), [])

    def test_link_409_then_success(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "POST /unstack", "status": 409}])
        self.assertIn("LINKED: stack 7", self.link("101,102"))
        self.assertEqual(len(self.sent("/unstack")), 2)
        self.set(faults=[{"match": "POST /add", "status": 409}])
        self.assertIn("ADDED: #103 to stack 7", self.link("101,102,103"))

    def test_link_409_gives_up(self):
        self.stacked(101, 102)
        self.set(faults=[{"match": "POST /add", "status": 409}] * 4)
        out = self.link("101,102,103", code=1)
        self.assertRegex(out, r"^ERROR: .*4 tries")
        self.assertEqual(len(self.writes()), 4)

    def test_link_lost_create_reply_not_repeated(self):
        for status in (None, 502):
            self.set(stacks=[], next_stack=7, faults=[{"match": "POST /stacks$", "status": status, "apply": True}])
            before = len(self.writes())
            self.assertEqual(self.link("101,102"), "LINKED: stack 7  PRS: #101 #102\n")
            self.assertEqual(len(self.writes()) - before, 1)

    def test_link_lost_create_reply_not_applied_is_sent_again(self):
        self.set(faults=[{"match": "POST /stacks$", "status": None}])
        self.assertEqual(self.link("101,102"), "LINKED: stack 7  PRS: #101 #102\n")
        self.assertEqual(len(self.writes()), 2)

    def test_link_lost_add_reply_not_repeated(self):
        self.stacked(101, 102)
        self.set(faults=[{"match": "POST /add", "status": None, "apply": True}])
        self.assertEqual(self.link("101,102,103"),
                         "ADDED: #103 to stack 1\nLINKED: stack 1  PRS: #101 #102 #103\n")
        self.assertEqual(len(self.writes()), 1)

    def test_link_lost_unstack_reply(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "POST /unstack", "status": None, "apply": True}])
        self.assertEqual(self.link("101,102"), "UNSTACKED: stack 1\nLINKED: stack 7  PRS: #101 #102\n")
        self.assertEqual(len(self.sent("/unstack")), 1)

    def test_link_lost_unstack_then_refused_retry_stays_unknown(self):
        """The first unstack is still being worked on when the retry is refused, and applies afterwards."""
        for retry in ({"status": 409, "apply": True}, {"status": 404, "drop": 1}):
            create = {"match": "POST /stacks$", "status": 422, "message": "Validation Failed"}
            faults = [{"match": "POST /unstack", "status": None}, {"match": "POST /unstack", **retry}]
            self.set(stacks=[], next_stack=7, faults=faults + [create])
            self.stacked(102, 101, number=1)
            out = self.link("101,102", code=1)
            self.assertEqual(out, "UNSTACKED: stack 1\nERROR: gh: Validation Failed (HTTP 422)\n"
                                  "UNLINKED: #101 #102 may now be in no stack (gh: Validation Failed (HTTP 422)); "
                                  "run link again\n", retry)
            self.set(stacks=[], next_stack=7, faults=faults)
            self.stacked(102, 101, number=1)
            self.assertEqual(self.link("101,102"), "UNSTACKED: stack 1\nLINKED: stack 7  PRS: #101 #102\n", retry)

    def test_link_lost_add_applied_after_a_refused_retry(self):
        self.stacked(101, 102)
        self.set(faults=[{"match": "POST /add", "status": None}, {"match": "POST /add", "status": 409, "apply": True}])
        self.assertEqual(self.link("101,102,103"),
                         "ADDED: #103 to stack 1\nLINKED: stack 1  PRS: #101 #102 #103\n")

    def test_link_listed_pr_merged_before_stacks_read(self):
        self.stacked(101, 102)
        self.set(faults=[{"match": "GET /stacks?", "merge": 101}])
        self.assertRegex(self.link("101,102", code=3), r"^REFUSED: #101 is merged")
        self.assertEqual(self.writes(), [])

    def test_link_bottom_merges_during_409_wait(self):
        self.stacked(101, 102)
        self.set(faults=[{"match": "POST /add", "status": 409, "merge": 101}])
        self.assertRegex(self.link("101,102,103", code=3), r"^REFUSED: #101 is merged")
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.sent("/unstack"), [])
        self.assertEqual(self.stacks(), {1: [101, 102]})

    def test_link_relinked_by_another_is_not_named(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "GET /stacks?", "skip": 2, "link": [101, 102, 103]}])
        out = self.link("101,102", code=3)
        self.assertRegex(out, r"^UNSTACKED: stack 1\nREFUSED: #103 .*\n$")
        self.assertNotIn("UNLINKED", out)

    def test_link_two_line_422_is_not_retried(self):
        self.set(faults=[{"match": "POST /stacks$", "status": 422, "message": "first line\nsecond line"}])
        self.assertEqual(self.link("101,102", code=1), "ERROR: gh: first line second line (HTTP 422)\n")
        self.assertEqual(len(self.writes()), 1)

    def test_link_lost_create_applied_then_bottom_merges(self):
        self.set(faults=[{"match": "POST /stacks$", "status": None, "apply": True, "merge": 101}])
        self.assertEqual(self.link("101,102", code=3),
                         "LINKED: stack 7  PRS: #101 #102\nREFUSED: #101 is merged\n")
        self.assertEqual(len(self.writes()), 1)

    def test_link_lost_create_applied_then_pr_added_on_top(self):
        self.set(faults=[{"match": "POST /stacks$", "status": None, "apply": True, "top": 103}])
        out = self.link("101,102", code=3)
        self.assertRegex(out, r"^LINKED: stack 7  PRS: #101 #102\nREFUSED: #103 \(stack 7\) .*\n$")
        self.assertEqual(len(self.writes()), 1)

    def test_link_lost_create_applied_then_404_prints_linked(self):
        self.set(faults=[{"match": "POST /stacks$", "status": None},
                         {"match": "POST /stacks$", "status": 404, "apply": True}])
        out = self.link("101,102", code=1)
        self.assertRegex(out, r"^LINKED: stack 7  PRS: #101 #102\nERROR: .*write access.*\n$")

    def test_link_lost_unstack_applied_around_merged_pr(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "POST /unstack", "status": None, "apply": True, "merge": 101}])
        out = self.link("101,102", code=1)
        self.assertRegex(out, r"^UNSTACKED: stack 1\nREFUSED: #101 is merged\n"
                              r"UNLINKED: #102 may now be in no stack \(#101 is merged\); run link again\n$")
        self.assertEqual(len(self.writes()), 1)

    def test_link_lost_unstack_keeping_open_pr(self):
        self.stacked(102, 101)
        self.set(locked=[102], faults=[{"match": "POST /unstack", "status": None, "apply": True}])
        out = self.link("101,102", code=1)
        self.assertRegex(out, r"^ERROR: unstacking stack 1 left #102 in it\nUNLINKED: #101 may now be in no stack ")
        self.assertEqual(len(self.writes()), 1)

    def test_link_create_fails_after_unstack(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "POST /stacks$", "status": 422, "message": "Validation Failed"}])
        out = self.link("101,102", code=1)
        self.assertEqual(out, "UNSTACKED: stack 1\nERROR: gh: Validation Failed (HTTP 422)\n"
                              "UNLINKED: #101 #102 are now in no stack (gh: Validation Failed (HTTP 422)); "
                              "run link again\n")

    def test_link_unlinked_after_stacks_off_exits_9(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "GET /stacks?", "status": 404, "skip": 2}])
        out = self.link("101,102", code=9)
        self.assertRegex(out, r"STACK: OFF .*\nUNLINKED: #101 #102 are now in no stack")

    def test_link_unstack_outcome_unknown(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "POST /unstack", "status": None, "apply": True},
                         {"match": "GET /stacks?", "status": None, "skip": 2}])
        out = self.link("101,102", code=1)
        self.assertRegex(out, r"^ERROR: .*\nUNLINKED: #101 #102 may now be in no stack \(")
        self.assertEqual(len(self.writes()), 1)

    def test_link_second_unstack_refused_names_first(self):
        for status in (422, 429):
            self.set(stacks=[], faults=[{"match": "POST /stacks/2/unstack", "status": status}])
            self.stacked(101, 102, number=1)
            self.stacked(103, 104, number=2)
            out = self.link("101,102,103,104", code=1)
            self.assertRegex(out, r"\nUNLINKED: #101 #102 are now in no stack \(")

    def test_link_200_unstack_keeping_a_pr(self):
        self.stacked(102, 101)
        self.set(locked=[102])
        out = self.link("101,102", code=1)
        self.assertRegex(out, r"^ERROR: .*#102.*\nUNLINKED: #101 are now in no stack \(")
        self.assertEqual(len(self.writes()), 1)

    def test_link_refused_unstack_says_nothing_unlinked(self):
        self.stacked(102, 101)
        for status in (422, 429):
            self.set(faults=[{"match": "POST /unstack", "status": status}])
            out = self.link("101,102", code=1)
            self.assertNotIn("UNLINKED", out)
            self.assertIn("ERROR:", out)

    def test_link_create_unknown_says_may(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "POST /stacks$", "status": None},
                         {"match": "POST /stacks$", "status": 422,
                          "message": "Pull request #101 is already part of a stack"}])
        out = self.link("101,102", code=1)
        self.assertRegex(out, r"\nUNLINKED: #101 #102 may now be in no stack \(")
        self.set(stacks=[], faults=[{"match": "POST /stacks$", "status": 422,
                                     "message": "Pull request #101 is already part of a stack"}])
        self.stacked(102, 101)
        self.assertIn("may now be in no stack", self.link("101,102", code=1))

    def test_link_404_stack_gone_decides_again(self):
        self.stacked(101, 102)
        self.set(faults=[{"match": "POST /add", "status": 404, "drop": 1}])
        self.assertEqual(self.link("101,102,103"), "LINKED: stack 7  PRS: #101 #102 #103\n")

    def test_link_404_without_write_access(self):
        self.stacked(101, 102)
        for match, prs in (("POST /add", "101,102,103"), ("POST /stacks$", "103,104")):
            self.set(faults=[{"match": match, "status": 404}])
            before = len(self.writes())
            self.assertRegex(self.link(prs, code=1), r"^ERROR: .*write access")
            self.assertEqual(len(self.writes()) - before, 1)

    def test_link_create_422(self):
        self.set(faults=[{"match": "POST /stacks$", "status": 422, "message": "Validation Failed",
                          "body": {"message": "Validation Failed", "errors": [{"message": "not linear"}]}}])
        self.assertEqual(self.link("101,102", code=1),
                         "ERROR: gh: Validation Failed (HTTP 422): not linear\n")
        self.assertEqual(len(self.writes()), 1)

    def test_link_add_429(self):
        self.stacked(101, 102)
        self.set(faults=[{"match": "POST /add", "status": 429, "message": "rate limit"}])
        self.assertEqual(self.link("101,102,103", code=1), "ERROR: gh: rate limit (HTTP 429)\n")
        self.assertEqual(len(self.writes()), 1)

    def test_link_unstack_429(self):
        self.stacked(102, 101)
        self.set(faults=[{"match": "POST /unstack", "status": 429, "message": "rate limit"}])
        self.assertEqual(self.link("101,102", code=1), "ERROR: gh: rate limit (HTTP 429)\n")
        self.assertEqual(len(self.writes()), 1)


class Merge(StubBase):
    def setUp(self):
        super().setUp()
        self.stacked(101, 102, 103)

    def puts(self):
        return self.sent("/merge-async")

    def test_merge_polls_to_merged(self):
        self.set(merge=[PENDING, PENDING, MERGED])
        self.assertEqual(self.merge(),
                         f"WILL MERGE: #101  HEAD: pr-101@{sha(101)}\n"
                         f"WILL MERGE: #102  HEAD: pr-102@{sha(102)}\n"
                         f"ASKED: uuid u-1\nMERGED: {'f' * 40}\n")
        (put,) = self.puts()
        self.assertEqual([put[i + 1] for i, x in enumerate(put) if x == "-f"],
                         [f"sha={sha(102)}", "merge_method=squash"])
        self.assertEqual(put[put.index("-X") + 1], "PUT")
        self.assertFalse(any("merge_action" in x or "bypass_rules" in x for x in put))

    def test_merge_method_flag(self):
        self.merge(102, "--method", "rebase")
        self.assertIn("merge_method=rebase", self.puts()[0])

    def test_merge_takes_the_head_in_capitals(self):
        self.change(102, head={"ref": "pr-102", "sha": "a" * 40, "repo": {"full_name": "octo/demo"}})
        self.merge(head="A" * 40)

    def test_merge_skips_merged_below(self):
        self.change(101, state="closed", merged_at=MERGED_AT)
        out = self.merge()
        self.assertNotIn("#101", out)
        self.assertIn("WILL MERGE: #102", out)
        self.assertFalse([c for c in self.calls() if any("/compare/" in x for x in c)])

    def test_merge_usage(self):
        for args in (["--head", "abc"], ["--head", sha(102), "--uuid", "u-1"], ["--uuid", "u-1", "--dry-run"], [],
                     ["--uuid", ""]):
            self.stack("merge", "--pr", 102, *args, code=2)
        self.stack("merge", "--pr", "branch", "--uuid", "u-1", code=2)
        self.assertEqual(self.calls(), [])

    def test_merge_polls_to_failure(self):
        self.set(merge=[PENDING, result("failed", message="Stack needs to be rebased")])
        self.assertTrue(self.merge(code=4).endswith("ASKED: uuid u-1\nFAILED: Stack needs to be rebased\n"))

    def test_merge_polls_to_pending(self):
        self.set(merge=[PENDING])
        out = self.merge(102, "--max", "0.3", code=5)
        self.assertTrue(out.endswith(f"PENDING: uuid u-1  go on with: merge --pr 102 --uuid u-1 --repo {self.tmp}\n"))
        self.assertEqual(len(self.puts()), 1)
        self.assertIn("PENDING:", self.merge(102, "--max", "0", code=5))  # one look even with no time

    def test_merge_hint_quotes_the_pr_and_leaves_out_the_default_folder(self):
        self.set(merge=[PENDING])
        r = subprocess.run([sys.executable, str(SCRIPT), "merge", "--pr", "#102", "--uuid", "u-1", "--max", "0"],
                           capture_output=True, text=True, env=self.env, cwd=str(self.tmp), timeout=60)
        self.assertEqual(r.stdout, "PENDING: uuid u-1  go on with: merge --pr '#102' --uuid u-1\n", r.stderr)

    def test_merge_uuid_goes_on(self):
        self.set(merge=[PENDING, MERGED])
        self.assertEqual(self.stack("merge", "--pr", 102, "--uuid", "u-1"), f"MERGED: {'f' * 40}\n")
        self.assertEqual(self.writes(), [])
        self.assertTrue(all(any("/merge-async/u-1" in x for x in c) for c in self.calls()))

    def test_merge_uuid_unknown(self):
        out = self.stack("merge", "--pr", 102, "--uuid", "u-9", code=1)
        self.assertRegex(out, r"^ERROR: no merge request u-9 .*24 hours")

    def test_merge_refuses_moved_head(self):
        out = self.merge(head="0" * 40, code=3)
        self.assertRegex(out, rf"^REFUSED: #102 has moved.*{sha(102)}.*{'0' * 40}")
        self.assertEqual(self.writes(), [])

    def test_merge_refuses_n_merged_before_stacks_read(self):
        for extra in ((), ("--dry-run",)):
            self.set(faults=[{"match": "GET /stacks?", "merge": 102}])
            self.change(102, state="open", merged_at=None)
            out = self.merge(102, *extra, code=3)
            self.assertEqual(out, "REFUSED: #102 is already merged\n", extra)
        self.assertEqual(self.writes(), [])

    def test_merge_refuses_head_moved_before_stacks_read(self):
        self.set(faults=[{"match": "GET /stacks?", "push": 102}])
        out = self.merge(code=3)
        self.assertRegex(out, rf"^REFUSED: #102 has moved: its head is {'9' * 40}, not {sha(102)}\n$")
        self.assertEqual(self.writes(), [])

    def test_merge_refuses_draft_below(self):
        for n in (101, 102):
            self.change(n, draft=True)
            self.assertRegex(self.merge(code=3), rf"^REFUSED: #{n} is a draft")
            self.change(n, draft=False)
        self.change(103, draft=True)  # above N
        self.merge()

    def test_merge_refuses_closed_below(self):
        self.change(101, state="closed")
        self.assertRegex(self.merge(code=3), r"^REFUSED: #101 is closed")
        self.assertEqual(self.writes(), [])

    def test_merge_refuses_merged_n(self):
        self.change(102, state="closed", merged_at=MERGED_AT)
        self.assertRegex(self.merge(code=3), r"^REFUSED: #102 is already merged")
        self.assertEqual(self.writes(), [])

    def test_merge_refuses_branch_out_of_line(self):
        for status in ("diverged", "behind"):
            self.set(compare={f"{sha(101)}...{sha(102)}": status})
            out = self.merge(code=3)
            self.assertRegex(out, r"^REFUSED: .*#101.*#102.*rebase")
        self.set(compare={f"{sha(101)}...{sha(102)}": "identical"})
        self.merge()
        self.assertEqual(len(self.puts()), 1)

    def test_merge_refuses_unstacked(self):
        for n in (105,):
            self.assertEqual(self.merge(n, code=3), "REFUSED: #105 is in no stack; use gh pr merge\n")
        self.change(105, state="closed", merged_at=MERGED_AT)
        self.assertIn("is in no stack", self.merge(105, head="0" * 40, code=3))
        self.assertEqual(self.writes(), [])

    def test_merge_dry_run_writes_nothing(self):
        out = self.merge(102, "--dry-run")
        self.assertTrue(out.endswith(f"HEAD: pr-102@{sha(102)}\nDRY-RUN: nothing asked\n"))
        self.assertEqual(self.writes(), [])

    def test_merge_409_is_pending(self):
        for head, note in ((sha(102), ""), ("9" * 40, f"  (that request is for head {'9' * 40}, not --head)")):
            body = result("pending", message="exists", uuid="u-2", expected_head_sha=head)
            self.set(faults=[{"match": "PUT /merge-async", "status": 409, "body": body}])
            before = len(self.calls())
            out = self.merge(code=5)
            self.assertTrue(out.endswith(f"PENDING: uuid u-2{note}  go on with: merge --pr 102 --uuid u-2 "
                                         f"--repo {self.tmp}\n"), out)
            self.assertFalse([c for c in self.calls()[before:] if any("/merge-async/" in x for x in c)])
        self.assertEqual(len(self.puts()), 2)  # one per run

    def test_merge_lost_put_reply_is_unknown(self):
        for status in (None, 500):
            self.set(faults=[{"match": "PUT /merge-async", "status": status}])
            before = len(self.puts())
            out = self.merge(code=6)
            self.assertRegex(out, r"\nUNKNOWN: .*may be merging.*do not ask again.*status --pr 102")
            self.assertEqual(len(self.puts()) - before, 1)

    def test_merge_put_timeout_is_unknown(self):
        import tempo_stack
        self.set(faults=[{"match": "PUT /merge-async", "status": None, "sleep": 20}])
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch.object(tempo_stack, "TIMEOUT", 3), \
                contextlib.redirect_stdout(out):
            code = tempo_stack.main(["merge", "--pr", "102", "--head", sha(102), "--repo", str(self.tmp)])
        self.assertEqual(code, 6, out.getvalue())
        self.assertIn("UNKNOWN:", out.getvalue())
        self.assertEqual(len(self.puts()), 1)

    def test_merge_poll_blip(self):
        self.set(faults=[{"match": "GET /merge-async/", "status": None}, {"match": "GET /merge-async/", "status": 429},
                         {"match": "GET /merge-async/", "status": 502}])
        self.assertIn("MERGED:", self.merge())
        self.assertEqual(len(self.puts()), 1)

    def test_poll_409_names_uuid(self):
        for status in (409, 403):
            self.set(faults=[{"match": "GET /merge-async/", "status": status, "message": "no"}])
            out = self.merge(code=1)
            self.assertRegex(out, rf"\nERROR: gh: no \(HTTP {status}\)  go on with: merge --pr 102 --uuid u-1")

    def test_merge_uuid_not_a_repo_is_error(self):
        self.set(faults=[{"match": "GET /merge-async/", "exit": 1,
                          "stderr": "failed to run git: fatal: not a git repository\n"}])
        out = self.stack("merge", "--pr", 102, "--uuid", "u-1", code=1)
        self.assertRegex(out, r"^ERROR: .*not a git repository")
        self.assertEqual(len(self.calls()), 1)

    def test_merge_uuid_no_github_remote_is_error(self):
        self.set(faults=[{"match": "GET /merge-async/", "exit": 1,
                          "stderr": "unable to expand placeholder in path: none of the git remotes configured for "
                                    "this repository point to a known GitHub host\n"}])
        out = self.stack("merge", "--pr", 102, "--uuid", "u-1", code=1)
        self.assertRegex(out, r"^ERROR: .*unable to expand placeholder")
        self.assertEqual(len(self.calls()), 1)

    def test_merge_put_two_line_422_is_answered(self):
        self.set(faults=[{"match": "PUT /merge-async", "status": 422, "message": "first line\nsecond line"}])
        out = self.merge(code=1)
        self.assertTrue(out.endswith("\nERROR: gh: first line second line (HTTP 422)\n"), out)
        self.assertEqual(len(self.puts()), 1)

    def test_merge_enqueued(self):
        self.set(merge=[result("enqueued", message="Pull request is in the merge queue.")])
        self.assertTrue(self.merge(code=7).endswith("ENQUEUED: Pull request is in the merge queue.\n"))
        body = result("enqueued", message="Already queued")
        self.set(faults=[{"match": "PUT /merge-async", "status": 200, "body": body}])
        self.assertTrue(self.merge(code=7).endswith("ENQUEUED: Already queued\n"))
        self.assertEqual(len(self.puts()), 2)

    def test_merge_put_400(self):
        self.set(faults=[{"match": "PUT /merge-async", "status": 400,
                          "body": result("failed", message="Pull request is closed.")}])
        self.assertTrue(self.merge(code=4).endswith("\nFAILED: Pull request is closed.\n"))
        self.assertEqual(len(self.puts()), 1)

    def test_merge_put_already_merged(self):
        self.set(faults=[{"match": "PUT /merge-async", "status": 200, "body": MERGED}])
        out = self.merge()
        self.assertTrue(out.endswith(f"MERGED: {'f' * 40}\n"))
        self.assertNotIn("ASKED", out)
        self.assertEqual(len(self.puts()), 1)

    def test_merge_put_refused(self):
        for status in (403, 404, 422, 429):
            self.set(faults=[{"match": "PUT /merge-async", "status": status, "message": "no"}])
            before = len(self.puts())
            self.assertTrue(self.merge(code=1).endswith(f"\nERROR: gh: no (HTTP {status})\n"))
            self.assertEqual(len(self.puts()) - before, 1)


class Source(StubBase):
    def test_every_call_has_version_header_and_timeout(self):
        import tempo_stack
        self.assertEqual(tempo_stack.TIMEOUT, 60)
        self.stacked(102, 101)
        self.link("101,102")
        self.merge()
        for call in self.calls():
            self.assertEqual(call[:3], ["api", "-H", "X-GitHub-Api-Version: 2026-03-10"])
        real, seen = tempo_stack.tempo_ci.gh_run, []

        def spy(cwd, *args, **kw):
            seen.append(kw.get("timeout"))
            return real(cwd, *args, **kw)

        with mock.patch.dict(os.environ, self.env), mock.patch.object(tempo_stack.tempo_ci, "gh_run", spy), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_stack.main(["status", "--pr", "102", "--repo", str(self.tmp)])
        self.assertEqual(seen, [60, 60])

    def test_one_call_site(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(source.count("gh_run("), 1)
        for banned in ("subprocess.run", "tempo_ci.gh(", "pr_view("):
            self.assertNotIn(banned, source)

    def test_no_tempo_state_imports(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"^\s*(?:import|from) (tempo_\w+)", source, re.M)), {"tempo_ci"})

    def test_help_and_docstring(self):
        import tempo_stack
        for args in (["--help"], ["merge", "--help"]):
            r = self.run_script(*args)
            text = " ".join(r.stdout.split())
            self.assertIn("merge runs only when a person says merge", text)
            self.assertIn("does not judge readiness", text)
            self.assertIn("checks still run when no rule forbids it", text)
        for word in ("status --pr", "link --prs", "merge --pr", "STACK:", "PR: #N", "STACK: NONE", "STACK: OFF",
                     "LINKED:", "ADDED:", "UNCHANGED:", "UNSTACKED:", "UNLINKED:", "WILL MERGE:", "ASKED:",
                     "DRY-RUN:", "MERGED:", "FAILED:", "PENDING:", "ENQUEUED:", "UNKNOWN:", "REFUSED:", "ERROR:",
                     "0 done", "1 ERROR", "2 usage", "3 REFUSED", "4 FAILED", "5 PENDING", "6 UNKNOWN",
                     "7 ENQUEUED", "9 STACK: OFF"):
            self.assertIn(word, tempo_stack.__doc__)


if __name__ == "__main__":
    unittest.main()
