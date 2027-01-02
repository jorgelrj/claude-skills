"""The fast lane (#367): who runs in it, when a task leaves it, and the criteria a script checks.

Run: python3 -m unittest discover -s <plugin>/tests -p test_fast_lane.py -v
"""
import contextlib
import io
import json
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402
import tempo_state  # noqa: E402
import tempo_audit  # noqa: E402
import tempo_criteria  # noqa: E402
import tempo_flow  # noqa: E402
import tempo_lane  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
FAST = PLUGIN / "skills" / "orchestrator" / "references" / "fast-lane.md"
RAW = "# Raw Findings: T-001 / {lens} / R1\n\n## 1 Scope\n- Kind: FULL\n- Diff: {base}..{head}\n- Files: 1/1\n\n## 2 Candidates\n- NIL\n\n## 3 Checked and clean\n- all\n\n## 4 Set aside\n- NIL\n"
FINDINGS = "# Findings: T-001 / R1\n\n## 1 Scope\n- Round: 1 of 3. Kind: FULL\n- Diff: {base}..{head}\n\n## 2 Confirmed findings\n{found}\n\n## 6 Result\n- {result}\n"
ORDER = """# Work Order: T-001 / WO-01

## 2 Acceptance criteria
- Done-when map: DW-1 → AC-1; DW-2 → Ship: the PR body
{criteria}

## 5 Verification
- `{py} check.py ok` passes.
"""


class Routes(unittest.TestCase):
    def test_a_feature_names_two_agents_and_a_bug_three_plus_qa_for_a_screen(self):
        text = FAST.read_text(encoding="utf-8")
        rows = {m[1]: m for m in re.finditer(r"(?m)^\| (Feature|Bug) \| (.*?) \| (.*?) \|$", text)}
        self.assertEqual(re.findall(r"`(\w+)`", rows["Feature"][2]), ["builder", "reviewer"])
        self.assertEqual(re.findall(r"`(\w+)`", rows["Bug"][2]), ["reproducer", "builder", "reviewer"])
        self.assertRegex(rows["Feature"][3], r"`qa`.*screen")
        agents = {p.stem for p in (PLUGIN / "agents").glob("*.md")}
        named = set(re.findall(r"`(\w+)`", text.split("### 3.1.1 ")[1])) & agents
        self.assertEqual(named, {"architect", "reproducer", "builder", "reviewer", "qa"})
        self.assertIn("Call no `architect`", text)
        # a request that does not fit is triage's: the fit step turns the fast lane off, and tempo_next.py calls it
        self.assertEqual(tempo_flow.RULES["3.1.1 Fit"].where, "tempo_flow_plan.fit")
        state = {"task": "T-001", "flow": "FEATURE", "mode": "FULL", "stage": "TRIAGE", "status": "RUNNING",
                 "fast": True, "base_commit": "abc1234"}
        facts = {"dir": "/r/.tempo/T-001", "label": "T-001", "claimed": False, "scripts": "/s", "skill": "/k",
                 "held": {}, "ready": [], "files": frozenset(), "card": {}, "sync_due": False,
                 "names": {"repo": "/r", "cfg": "cfg"}}
        a = tempo_flow.next_action(state, facts)
        self.assertEqual(a["action"], "JUDGE fit")
        self.assertIn("--fast off", a["then"])
        a = tempo_flow.next_action({**state, "fast": False}, facts)
        self.assertEqual(a["action"], "AGENT triage")


class Task(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.repo = Path(t.name).resolve() / "repo"
        self.d = self.repo / ".tempo" / "T-001"
        self.d.mkdir(parents=True)
        state_seed.use(self, self.repo.parent / "cache")
        env = mock.patch.dict("os.environ", {"TEMPO_OWNER": "0", "TEMPO_NOTIFY": "0", "TEMPO_SUBAGENTS": str(self.repo.parent / "none")})
        env.start()
        self.addCleanup(env.stop)
        # tempo_state reads TEMPO_SUBAGENTS at import and keeps what it found: patched here too, else the reviewers below
        # are judged against this machine's own Claude Code metadata
        for p in (mock.patch.object(tempo_state, "SUBAGENTS", str(self.repo.parent / "none")),
                  mock.patch.dict(tempo_state.known_agent.__defaults__[0], clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.git("init", "-q", "-b", "main")
        (self.repo / ".git" / "info" / "exclude").write_text(".tempo/\n")
        self.base = self.commit(**{"app.py": "x = 1\n"})
        self.git("switch", "-q", "-c", "feat/x")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, **files):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def call(self, main, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = main([str(a) for a in args])
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else print(e.code) or 1
        return code, out.getvalue()

    def state(self, cmd, *args, code=0):
        got, out = self.call(tempo_state.main, cmd, self.d, *args)
        self.assertEqual(got, code, out)
        return out

    def start(self, *more):
        self.state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "T", "--base-branch", "main", "--base-commit", self.base,
                   "--task-branch", "feat/x", *more)
        self.state("set", "--lane", "S", "--stage", "REVIEW")

    def lane(self, head):
        return self.call(tempo_lane.main, self.d, "--repo", self.repo, "--base", self.base, "--head", head)

    def review(self, head, *lenses, found="- NIL", result="PASS"):
        (self.d / "review").mkdir(exist_ok=True)
        for lens in lenses:
            self.state("agent", "start", f"rev-{lens}", "--label", f"Review {lens}", "--output", f"review/{lens}-r1.md")
            (self.d / "review" / f"{lens}-r1.md").write_text(RAW.format(lens=lens, base=self.base, head=head))
        (self.d / "findings-r1.md").write_text(FINDINGS.format(base=self.base, head=head, found=found, result=result))


class Lane(Task):
    def test_the_switches_are_kept_and_shown(self):
        self.start("--fast")
        self.assertIn("· Fast", self.state("show"))
        self.assertIn("leaves the fast lane for lane M or L", self.state("set", "--fast", "off", code=1))
        self.state("set", "--lane", "M", "--fast", "off")
        self.assertNotIn("· Fast", self.state("show"))

    def test_a_small_change_stays_and_tests_and_docs_do_not_count(self):
        self.start("--fast")
        head = self.commit(**{"app.py": "x = 2\n", "tests/test_app.py": "y = 1\n" * 300, "README.md": "z\n" * 300, "i18n/en.json": "{}\n", "api.pb.go": "a\n" * 300})
        self.assertEqual(self.lane(head), (0, "LANE: S | 1 production files, 2 lines\n"))

    def test_a_fourth_file_moves_it_to_m_which_owes_the_spec_lens_with_its_commits_kept(self):
        self.start("--fast")
        head = self.commit(**{f"m{i}.py": "a = 1\n" for i in range(4)})
        self.assertEqual(self.lane(head), (3, "LANE: M | 4 production files (over 3)\n"))
        self.review(head, "correctness")
        for args in (("log", "REVIEW", "findings-r1.md", "PASS", "--to", "QA"), ("set", "--stage", "QA"), ("set", "--stage", "SHIP")):
            self.assertIn("4 production files", self.state(*args, code=1))
        _, out = self.call(tempo_audit.main, self.d, "--head", head, "--base", self.base, "--repo", self.repo)
        self.assertRegex(out, r"MISMATCH: 7 \| the fast lane does not fit: 4 production files")
        self.state("set", "--lane", "M", "--fast", "off")
        self.assertRegex(self.state("set", "--stage", "QA", code=1), r"MISSING: r1 spec")
        self.assertEqual(self.git("rev-parse", "feat/x"), head)
        self.assertNotIn("4 production files", self.state("set", "--stage", "QA", code=1))
        self.review(head, "correctness", "spec")
        self.state("set", "--stage", "QA")

    def test_a_production_file_named_like_a_test_counts(self):
        self.start("--fast")
        head = self.commit(**{"src/Contest.kt": "a\n" * 100, "src/Latest.kt": "a\n" * 100, "src/CartTest.kt": "a\n"})
        self.assertEqual(self.lane(head), (3, "LANE: M | 200 production lines (over 150)\n"))

    def test_a_high_finding_of_a_ci_round_moves_it_too(self):
        self.start("--fast")
        head = self.commit(**{"app.py": "x = 2\n"})
        self.review(head, "correctness")
        (self.d / "findings-ci-1-review.md").write_text(FINDINGS.format(base=self.base, head=head, found="### F-1: HIGH \u00b7 `app.py:1`", result="FAIL"))
        self.assertEqual(self.lane(head), (3, "LANE: M | a HIGH finding (findings-ci-1-review.md)\n"))

    def test_a_raise_of_the_lane_ends_the_fast_lane(self):
        self.start("--fast")
        self.state("set", "--lane", "M")
        self.assertNotIn("\u00b7 Fast", self.state("show"))

    def test_each_other_limit(self):
        self.start("--fast")
        for said, files in {"sensitive: DELETE (app.py)": {"app.py": "import os\nos.remove(p)\n"},
                            "151 production lines": {"long.py": "a = 1\n" * 151},
                            "dependency: package.json": {"package.json": "{}\n"},
                            "CI: .github/workflows/ci.yml": {".github/workflows/ci.yml": "on: push\n"},
                            "new screen: src/pages/Orders.tsx": {"src/pages/Orders.tsx": "export {}\n"},
                            "concurrency: app.py": {"app.py": "import threading\n"}}.items():
            self.breaks(said, files)

    def breaks(self, said, files):
        with self.subTest(said, files=files):
            self.git("reset", "-q", "--hard", self.base)
            code, out = self.lane(self.commit(**files))
            self.assertEqual(code, 3, out)
            self.assertRegex(out, r"^LANE: M \| .*" + re.escape(said))

    def test_the_common_forms_of_concurrency(self):
        self.start("--fast")
        for name, line in (("a.py", "with self._lock:"), ("a.go", "go worker(ch)"), ("a.dart", "await compute(parse, b);"), ("a.kt", "db.withTransaction { }"),
                           ("A.java", "Executors.newFixedThreadPool(4);"), ("a.py", "with session.begin():"), ("a.kt", "scope.launch { }"), ("a.kt", "val x = async { load() }")):
            self.breaks(f"concurrency: {name}", {name: line + "\n"})

    def test_every_dependency_manifest_and_ci_file(self):
        self.start("--fast")
        for name in ("requirements/base.txt", "environment.yml", "Directory.Packages.props", "mix.exs"):
            self.breaks(f"dependency: {name}", {name: "x\n"})
        for name in (".github/actions/x/action.yml", ".gitlab/ci/build.yml"):
            self.breaks(f"CI: {name}", {name: "x\n"})

    def test_a_high_finding_moves_it_too(self):
        self.start("--fast")
        head = self.commit(**{"app.py": "x = 2\n"})
        self.review(head, "correctness", found="### F-1: HIGH · `app.py:1`", result="FAIL")
        self.assertEqual(self.lane(head), (3, "LANE: M | a HIGH finding (findings-r1.md)\n"))

    def test_a_lane_jorge_set_stays_s_and_still_owes_the_security_review(self):
        self.start("--fast", "--keep-lane")
        head = self.commit(**{"app.py": "import os\nos.remove(p)\n"})
        code, out = self.lane(head)
        self.assertEqual(code, 0)
        self.assertIn("LANE: S | kept (set by Jorge): sensitive: DELETE", out)
        self.review(head, "correctness")
        self.assertRegex(self.state("set", "--stage", "QA", code=1), r"MISSING: r1 security")


CHECK = """import sys
print("Ran 1 test")
print("total: 3 rows")
sys.exit(0 if sys.argv[1] == "ok" else 1)
"""


TESTS = """import unittest
class Address(unittest.TestCase):
    def test_address(self): pass
class Skipped(unittest.TestCase):
    @unittest.skip("not here")
    def test_skipped(self): pass
"""
SERVER = """import http.server, sys, time
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"orders")
time.sleep(2)
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


class Criteria(Task):
    order = ORDER

    def run_it(self, *criteria, card="", **files):
        """The script on one Work Order: (exit code, what it printed, the report)."""
        py = Path(sys.executable).as_posix()
        self.head = self.commit(**{"check.py": CHECK, **files})
        (self.d / "task.md").write_text("# Task Card: T-001\n\n## 4 Clarity\n- DW-1: it works\n- DW-2: the PR says so" + card + "\n")
        (self.d / "wo-01.md").write_text(self.order.format(py=py, criteria="\n".join(f"- [AC-{n}] WHEN a, the system shall b. {c.replace('PY', py)}" for n, c in enumerate(criteria, 1))))
        (self.d / "integration.md").write_text(f"# Integration Report: T-001\n\n## 4 Verification\n- `t`: exit 0, run r1, TREE {self.head} clean AT /x\n\n## 5 Result\nPASS\n")
        code, out = self.call(tempo_criteria.main, self.d, "--repo", self.repo, "--worktree", self.repo, "--head", self.head, "--out", "qa-r1.md")
        return code, out, (self.d / "qa-r1.md").read_text()

    def test_tests_and_a_command_pass_and_the_report_is_accepted(self):
        self.start("--fast")
        code, out, report = self.run_it("Test: `PY check.py ok`. Live: NONE (guard: a test shows it).",
                                        "Test: t. Live: CLI · Check: `PY check.py ok` · Expect: exit 0, `3 rows`")
        self.assertEqual(code, 0, out)
        self.assertIn("RESULT: PASS  CHECK: PASS", out)
        self.assertRegex(report, r"- AC-1: PASS\. Method: TEST \(guard\)\..*Evidence: qa/AC-1\.txt, run \S+ TREE " + self.head[:7])
        self.assertIn("- AC-2: PASS. Method: LIVE-CLI.", report)
        self.assertIn("- DW-1: PASS. By: AC-1.", report)
        self.assertIn("- DW-2: STAGE.", report)
        self.assertIn("total: 3 rows", (self.d / "qa" / "AC-2.txt").read_text())
        self.assertEqual(tempo_audit.qa_report(self.d)[0].name, "qa-r1.md")

    def test_a_failing_test_and_another_output_fail(self):
        self.start("--fast")
        code, out, report = self.run_it("Test: `PY check.py no`. Live: NONE (guard: a test shows it).",
                                        "Test: t. Live: CLI · Check: `PY check.py ok` · Expect: `4 rows`")
        self.assertEqual(code, 1, out)
        self.assertIn("CHECK: PASS", out)
        self.assertRegex(report, r"- AC-1: FAIL\..*exit 1 in place of 0")
        self.assertRegex(report, r"- AC-2: FAIL\..*does not hold `4 rows`.*Reproduced: 2/2")
        self.assertIn("- AC-2 to WO-01:", report)

    def test_what_it_cannot_run_is_blocked_and_left_to_the_agent(self):
        self.start("--fast")
        code, out, report = self.run_it("Test: `PY check.py ok`. Live: NONE (guard: a test shows it).", "Test: t. Live: WEB /orders · Expect: a list",
                                        "Test: test_nowhere. Live: NONE (guard: a test shows it).", "Test: t. Live: API /orders · Check: `curl -sS -i http://localhost:1/x` · Expect: 200")
        self.assertEqual(code, 3, out)
        self.assertIn("LEFT: AC-2, AC-3, AC-4", out)
        self.assertRegex(report, r"- AC-2: BLOCKED\. Method: LIVE-WEB")
        self.assertRegex(report, r"## 6 Result\nFAIL")

    def test_an_expect_with_a_word_it_cannot_check_is_blocked(self):
        for said in ("exit 0, prints 4 rows and the order is cancelled", "exit 0, the output does not hold `3 rows`", "`3 rows` or `4 rows`", "a list", "200 rows"):
            with self.assertRaises(tempo_criteria.Blocked, msg=said):
                tempo_criteria.expected(said)
        for said in ("`exit 2`", "`exit code 2`, `gone`", '"exit 2"'):
            self.assertEqual(tempo_criteria.expected(said)[0], 2, said)
        for said in ("`201`, `id`", "`HTTP 201`, `id`"):
            self.assertEqual(tempo_criteria.expected(said, api=True), (0, "201", ["id"]), said)
        self.assertEqual(tempo_criteria.expected("`201`"), (0, None, ["201"]))  # what a command prints
        self.assertEqual(tempo_criteria.expected("exit 2, HTTP 404 and the body holds `a, not b`"), (2, "404", ["a, not b"]))
        self.start("--fast")
        code, out, _ = self.run_it("Test: t. Live: CLI · Check: `PY check.py ok` · Expect: exit 0, prints 4 rows")
        self.assertEqual(code, 3, out)
        self.assertIn("LEFT: AC-1", out)

    def test_a_test_name_must_be_a_test_its_command_runs(self):
        self.start("--fast")
        self.order = ORDER + "- `{py} -m unittest tests/test_address.py` passes.\n"
        files = {"tests/test_address.py": TESTS.split("class Skipped")[0], "tests/__init__.py": ""}
        code, out, _ = self.run_it("Test: test_add. Live: NONE (guard: x).", "Test: test_address. Live: NONE (guard: x).",
                                   "Test: `PY -m unittest tests/test_address.py -k test_add`. Live: NONE (guard: x).", **files)
        self.assertEqual(code, 3, out)
        self.assertRegex(out, r"AC-1: BLOCKED(.|\n)*AC-2: PASS(.|\n)*AC-3: BLOCKED \| no test of exactly the name")

    def test_a_run_whose_tests_were_skipped_is_blocked(self):
        self.start("--fast")
        code, out, _ = self.run_it("Test: `PY -m unittest tests.test_a.Skipped`. Live: NONE (guard: x).", **{"tests/test_a.py": TESTS, "tests/__init__.py": ""})
        self.assertEqual(code, 3, out)
        self.assertIn("AC-1: BLOCKED | the command skipped a test", out)
        # A Check that runs a test is held to the same: a skipped one shows nothing.
        code, out, _ = self.run_it("Test: t. Live: CLI · Check: `PY -m unittest tests.test_a.Skipped` · Expect: exit 0", "Test: t. Live: CLI · Check: `PY -m unittest tests.test_a.Address` · Expect: exit 0")
        self.assertRegex(out, r"AC-1: BLOCKED \| the command skipped a test(.|\n)*AC-2: PASS")
        for text, counts in {"Tests:       5 skipped, 5 total": (None, 5, 5), "Test Suites: 1 passed, 1 total\nTests:       4 skipped, 1 passed, 5 total": (1, 4, 4),
                             "==== 1 skipped in 0.01s ====": (None, 1, 0), "3 passed, 2 deselected in 0.1s": (3, 0, 0), "ok  \tpkg\t0.01s": (None, 0, 0),
                             "00:01 +4 ~1: All tests passed!": (4, 1, 0), "test result: ok. 3 passed; 0 failed; 1 ignored; 0 measured": (3, 1, 0)}.items():
            self.assertEqual(tempo_criteria.tally(text), counts, text)
        self.assertRegex("?   pkg [no test files]", tempo_criteria.NO_TEST)

    def test_an_api_is_its_own_server_and_is_waited_for(self):
        self.start("--fast")
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        url, py = f"http://127.0.0.1:{port}", shlex.quote(sys.executable)
        api = {"name": "api", "kind": "api", "start": f"{py} server.py {port}", "url": url}
        ask = f"Test: t. Live: API /x · Check: `curl -sS -i {url}/x` · Expect: "
        with mock.patch.object(tempo_criteria.tempo_procs, "cfg", side_effect=lambda *a: json.dumps({"surfaces": [api]})):
            code, out, _ = self.run_it(ask + "200, `orders`", ask + "`orders`", **{"server.py": SERVER})
            self.assertEqual(code, 3, out)
            self.assertRegex(out, r"AC-1: PASS(.|\n)*AC-2: BLOCKED \| its Expect names no HTTP status")
            with socket.create_server(("127.0.0.1", port)):
                self.assertIn("AC-1: BLOCKED | something else already answers", self.run_it(ask + "200", **{"n": "1"})[1])
            del api["url"]
            self.assertIn("AC-1: BLOCKED | the config offers no single api surface", self.run_it(ask + "200", **{"n": "2"})[1])

    def test_a_done_when_step_with_no_later_stage_fails(self):
        self.start("--fast")
        self.order = ORDER.replace("DW-1 → AC-1; DW-2 → Ship: the PR body", "DW-1 → the whole change; DW-2 → AC-1")
        code, out, report = self.run_it("Test: `PY check.py ok`. Live: NONE (guard: x).")
        self.assertEqual(code, 1, out)
        self.assertIn("- DW-1: FAIL.", report)
        self.order = self.order.replace("the whole change", "the docs page shows it")
        self.assertIn("- DW-1: FAIL.", self.run_it("Test: `PY check.py ok`. Live: NONE (guard: x).", again="1")[2])
        self.order = self.order.replace("the docs page shows it", "Docs (the page)")
        self.assertIn("- DW-1: STAGE.", self.run_it("Test: `PY check.py ok`. Live: NONE (guard: x).", again="2")[2])

    def test_the_name_filters_of_each_runner_and_a_redirection(self):
        for cmd, names in {"cargo test test_add": ["test_add"], "cargo test -p cart --test api -- --test-threads 1 adds": ["adds"], "cargo test --test api": [],
                           "bundle exec rspec spec/a_spec.rb -e 'adds two'": ["adds two"], "go test -v ./cart -run '^TestAdd$'": ["TestAdd"]}.items():
            self.assertEqual(tempo_criteria.filters(cmd), names, cmd)
        self.start("--fast")
        code, out, _ = self.run_it("Test: `PY -m unittest tests/test_a.py 2>&1`. Live: NONE (guard: x).", "Test: `PY -m unittest tests/test_a.py | cat`. Live: NONE (guard: x).",
                                   **{"tests/test_a.py": TESTS.split("class Skipped")[0], "tests/__init__.py": ""})
        self.assertRegex(out, r"AC-1: PASS(.|\n)*AC-2: BLOCKED")

    def test_the_orders_line_wins_and_a_dropped_criterion_is_left_out(self):
        self.start("--fast")
        (self.d / "repro.md").write_text("# Repro\n\n## 5 Acceptance criteria\n- [AC-1] It passes. Test: the reproduction test in §2. Live: NONE (bar: x).\n"
                                         "- [AC-2] DROPPED (esc-1.md, 2026-12-01). Was: it fails.\n")
        (self.d / "esc-1.md").write_text("# Escalation\n\n## 2 Kind\nLOOP-LIMIT\n\n## 6 Answer\nc\n")
        code, out, _ = self.run_it("Test: `PY check.py ok`. Live: NONE (bar: x).", "Test: `PY check.py no`. Live: NONE (guard: x).")
        self.assertEqual(code, 0, out)
        self.assertNotIn("AC-2", out)
        # Its Done-when step, when it had no other criterion, is set aside by the same answer.
        self.order = ORDER.replace("DW-2 → Ship: the PR body", "DW-2 → AC-2")
        code, out, report = self.run_it("Test: `PY check.py ok`. Live: NONE (bar: x).", again="1", card=" NOT BUILT: its criterion was dropped (Jorge, esc-1.md)")
        self.assertEqual(code, 0, out)
        self.assertIn("- DW-2: NOT BUILT.", report)
        for n, answer in enumerate(("NIL", "Autopilot: accepted (c), 2026-12-01"), 2):
            (self.d / "esc-1.md").write_text(f"# Escalation\n\n## 2 Kind\nLOOP-LIMIT\n\n## 6 Answer\n{answer}\n")
            self.assertNotIn("- DW-2: NOT BUILT.", self.run_it("Test: `PY check.py ok`. Live: NONE (bar: x).", again=str(n), card=" NOT BUILT: dropped (Jorge, esc-1.md)")[2], answer)

    def test_the_documented_command_runs_from_the_main_checkout(self):
        self.start("--fast")
        self.run_it("Test: `PY check.py ok`. Live: NONE (guard: x).")
        self.git("switch", "-q", "main")
        tree = self.repo.parent / "wt" / "T-001-int"
        self.git("worktree", "add", "-q", str(tree), "feat/x")
        scripts = PLUGIN / "skills" / "orchestrator" / "scripts"
        fill = {"<run>": [sys.executable, str(scripts / "tempo_run.py")], "<crit>": [sys.executable, str(scripts / "tempo_criteria.py")], "<dir>": [str(self.d)], "<repo>": [str(self.repo)],
                "<git.worktree_root>/<task-id>-int": [str(tree)], "<the worktree QA gets>": [str(tree)], "<the same worktree>": [str(tree)], "<head>": [self.git("rev-parse", "feat/x")], "qa-r<N>.md": ["qa-r1.md"]}
        for doc in (FAST, PLUGIN / "skills" / "orchestrator" / "references" / "qa.md"):
            line = re.search(r"`(<run> [^`]*--label criteria [^`]*)`", doc.read_text(encoding="utf-8"))[1]
            words = [x for w in re.findall(r"<git\.worktree_root>/<task-id>-int|qa-r<N>\.md|<[^>]+>|\S+", line) for x in fill.get(w, [w])]
            r = subprocess.run(words, cwd=self.repo, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
