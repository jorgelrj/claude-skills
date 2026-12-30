"""Tests for tempo_next.py, which prints the one next action of a task from its stored state and writes nothing.

Run: python3 plugins/tempo/tests/run_tests.py test_next
"""
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
NEXT = SCRIPTS / "tempo_next.py"
FIXTURE = Path(__file__).resolve().parent / "state_fixture.py"
RELEASED = "7d2f873"  # the release of TEMPO 0.56.0
sys.path.insert(0, str(SCRIPTS))
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

AGENTS = {"agent-1": {"label": "scout-x", "output": "explore/x.md", "prompt": "prompts/scout-x.md"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo" / ".tempo"
        self.root.mkdir(parents=True)
        self.cache = self.tmp / "cache"
        state_seed.use(self, self.cache)

    def task(self, tid="T-001", stage="REVIEW", status="RUNNING", **extra):
        return state_seed.seed_task(self.root, tid, {"task": tid, "flow": "FEATURE", "mode": "FULL", "stage": stage,
                                                     "status": status, "next": None, "waiting": None, **extra})

    def claimed(self, tid="T-009"):
        return state_seed.seed_claim(self.root, tid, 0)

    def run_next(self, *args, env=None):
        return subprocess.run([sys.executable, str(NEXT), *map(str, args)], capture_output=True, text=True,
                              encoding="utf-8", env={**os.environ, **(env or {})})

    def answer(self, *args, **kwargs):
        r = self.run_next(*args, **kwargs)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def fields(self, out):
        got = {"do": []}
        for line in out.splitlines():
            name, _, value = line.partition(": ")
            if name == "DO":
                got["do"].append(value)
            else:
                got[name.lower()] = value
        return got


class Prints(Base):
    def test_a_running_task(self):
        d = self.task(next="REVIEW round 2")
        out = self.answer(d)
        self.assertEqual([line.split(":")[0] for line in out.splitlines()],
                         ["TASK", "STAGE", "ACTION", "DO", "THEN", "WHY"])
        self.assertIn(f"TASK: T-001  {d.as_posix()}\n", out)
        self.assertIn("STAGE: REVIEW\n", out)
        self.assertIn("ACTION: READ section\n", out)
        for words in ("§3.10", "§2 and §4", '"REVIEW round 2"'):
            self.assertIn(words, out)

    def test_json_holds_the_same_answer(self):
        d = self.task(agents=AGENTS, next="scouts")
        plain, got = self.fields(self.answer(d)), json.loads(self.answer(d, "--json"))
        self.assertEqual(set(got), {"task", "dir", "stage", "action", "do", "then", "why"})
        self.assertIsInstance(got["do"], list)
        self.assertEqual(plain["task"], f"{got['task']}  {got['dir']}")
        for key in ("stage", "action", "do", "then", "why"):
            self.assertEqual(got[key], plain[key], key)

    def test_a_ready_followup_is_found_from_the_stored_prs(self):
        url = "https://github.com/acme/widgets/pull/7"
        d = self.task(stage="DONE", status="DONE", prs=[{"url": url, "state": "MERGED", "main": True}],
                      followups=[{"id": "F-1", "text": "update the client", "after": [url], "status": "OPEN"}])
        self.assertIn("ACTION: READ followup\n", self.answer(d))

    def test_a_child_is_asked_by_its_own_state_not_the_parents_record_of_it(self):
        web = self.task("T-002", "BUILD")  # reopened since the parent last looked
        api = self.task("T-003", "DONE", "DONE")  # ended since then
        parent = self.task(stage="REPOS", children={"web": {"folder": str(web), "status": "FAILED", "stage": "BUILD"},
                                                    "api": {"folder": str(api), "status": "RUNNING", "stage": "BUILD"}})
        out = self.answer(parent)
        self.assertIn(web.as_posix(), out)
        self.assertNotIn(api.as_posix(), out)

    def test_a_folder_given_from_inside_the_repo(self):
        d = self.task()
        r = subprocess.run([sys.executable, str(NEXT), ".tempo/T-001"], capture_output=True, text=True,
                           encoding="utf-8", cwd=self.tmp / "repo")
        self.assertEqual(r.stdout, self.answer(d))

    def test_from_a_linked_worktree_the_paths_are_those_of_the_task(self):
        repo, worktree = self.tmp / "repo", self.tmp / "wt"
        for args in (("init", "-q"), ("-c", "user.name=t", "-c", "user.email=t@example.test", "-c",
                     "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "start"),
                     ("worktree", "add", "-q", "--detach", str(worktree))):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        d = self.task(stage="BUILD", status="WAITING-ON-JORGE", waiting="esc-1.md", agents=AGENTS)
        r = subprocess.run([sys.executable, str(NEXT), ".tempo/T-001"], capture_output=True, text=True,
                           encoding="utf-8", cwd=worktree)
        self.assertEqual((r.returncode, r.stdout), (0, self.answer(d)), r.stderr)
        for path in (f"{d.as_posix()}/esc-1.md", f"{d.as_posix()}/explore/x.md", f"{d.as_posix()}/prompts/scout-x.md"):
            self.assertIn(path, r.stdout)
        self.assertNotIn(worktree.as_posix(), r.stdout)

    def test_a_moved_task_is_told_by_its_marker(self):
        self.task(next="go")
        (self.tmp / "repo").rename(self.tmp / "renamed")
        self.assertIn("ACTION: READ section\n", self.answer(self.tmp / "renamed" / ".tempo" / "T-001"))


class Claimed(Base):
    def test_init_as_printed_leads_to_triage(self):
        d = self.claimed()
        out = self.answer(d)
        for words in ("STAGE: NIL\n", "ACTION: RUN init\n", "references/start.md"):
            self.assertIn(words, out)
        line = self.fields(out)["do"][1]
        for hole, value in (("<FEATURE|BUG>", "FEATURE"), ("<FULL|PLAN-ONLY>", "FULL"), ("<request, one line>", "x"),
                            ("<base branch>", "develop"), ("<the HEAD line of the base sync>", "0000000"),
                            ("<task branch>", "feat/x"), ("<limits.review_rounds>", "3"),
                            ("<limits.review_extensions>", "1"), ("<limits.qa_rounds>", "3")):
            self.assertIn(hole, line)
            line = line.replace(hole, value)
        r = subprocess.run([sys.executable, *shlex.split(line)[1:]], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        after = self.answer(d)
        self.assertIn("ACTION: READ section\n", after)
        self.assertIn("§3.1", after)

    def test_a_hostile_request_in_the_printed_command_runs_nothing(self):
        d = self.claimed()
        do = self.fields(self.answer(d))["do"]
        request = "it's $(touch pwned-1) `touch pwned-2` \"; touch pwned-3"
        line = do[1].replace("python3", shlex.quote(sys.executable), 1)
        for hole, value in (("<FEATURE|BUG>", "FEATURE"), ("<FULL|PLAN-ONLY>", "FULL"),
                            ("<request, one line>", request.replace("'", "'\\''")), ("<base branch>", "develop"),
                            ("<the HEAD line of the base sync>", "0000000"), ("<task branch>", "feat/x"),
                            ("<limits.review_rounds>", "3"), ("<limits.review_extensions>", "1"),
                            ("<limits.qa_rounds>", "3")):
            line = line.replace(hole, value)
        r = subprocess.run(line, shell=True, capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(p.name for p in self.tmp.glob("pwned*")), [])
        self.assertEqual(tempo_state.read_stored(d)["title"], request)

    def test_a_folder_with_no_claim_and_no_state_is_not_claimed(self):
        d = self.root / "T-002"
        d.mkdir()
        self.assertFalse(tempo_state.claimed(d))
        self.assertEqual(self.run_next(d).returncode, 1)

    def test_the_claim_query(self):
        d = self.claimed()
        self.assertTrue(tempo_state.claimed(d))
        self.assertFalse(tempo_state.claimed(self.task()))
        shutil.rmtree(d)
        self.assertFalse(tempo_state.claimed(d))
        d.mkdir()  # made again: no longer the claim's folder
        self.assertFalse(tempo_state.claimed(d))


class Exits(Base):
    def refused(self, r, code, words):
        self.assertEqual((r.returncode, r.stdout), (code, ""), r.stderr)
        self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
        self.assertIn(words, r.stderr)

    def test_no_task(self):
        self.task()
        for d in (self.tmp / "repo", self.root / "T-077"):
            with self.subTest(d.name):
                self.refused(self.run_next(d), 1, "no task")

    def test_a_broken_store_is_named(self):
        d = self.task()
        (self.cache / "tempo.db").write_bytes(b"not a database\n" * 300)
        self.refused(self.run_next(d), 2, "tempo.db")

    def test_a_stored_value_that_cannot_be_read(self):
        d = self.task()
        state_seed.break_state(d)
        self.refused(self.run_next(d), 2, "cannot be read")

    def test_old_files_that_wait_for_their_import(self):
        fixture = self.tmp / "old"
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
        made = subprocess.run([sys.executable, str(FIXTURE), "make", str(fixture), "--old"], capture_output=True,
                              text=True, env=env)
        self.assertEqual(made.returncode, 0, made.stderr)
        for line in made.stdout.splitlines():
            word, _, rest = line.partition(" ")
            if word == "export":
                name, value = shlex.split(rest)[0].split("=", 1)
                env[name] = value
            elif word == "unset":
                env.pop(rest, None)
        r = subprocess.run([sys.executable, str(NEXT), str(fixture / "repo" / ".tempo" / "T-001")],
                           capture_output=True, text=True, env=env)
        self.refused(r, 2, "NOT IMPORTED")


class Killed(Base):
    def sleeper(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def kill_and_compare(self, d):
        first = self.sleeper()
        state_seed.seed_session(first.pid, [d])
        before = self.run_next(d, env={"TEMPO_OWNER": str(first.pid)})
        first.kill()
        first.wait()
        after = self.run_next(d, env={"TEMPO_OWNER": str(self.sleeper().pid)})
        self.assertEqual((before.returncode, before.stderr), (0, ""))
        self.assertEqual((after.returncode, after.stdout.encode()), (0, before.stdout.encode()))

    def test_at_every_stage(self):
        for n, stage in enumerate(tempo_state.STAGES, 1):
            with self.subTest(stage):
                self.kill_and_compare(self.task(f"T-{n:03d}", stage, next=f"the step of {stage}"))

    def test_claimed_waiting_paused_and_with_agents(self):
        cases = {"claimed": self.claimed(),
                 "waiting": self.task("T-101", "SPEC", "WAITING-ON-JORGE", waiting="esc-1.md"),
                 "paused": self.task("T-102", "BUILD", paused={"at": "2026-01-01 10:00"}),
                 "agents": self.task("T-103", "BUILD", agents=AGENTS)}
        for name, d in cases.items():
            with self.subTest(name):
                self.kill_and_compare(d)


class WritesNothing(Base):
    def everything(self, d):
        con = sqlite3.connect(self.cache / "tempo.db")
        try:
            rows = list(con.iterdump())
        finally:
            con.close()
        files = {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}
        return rows, files

    def test_two_runs_print_the_same_and_change_nothing(self):
        cases = {"running": self.task(next="go"),
                 "waiting": self.task("T-002", "SPEC", "WAITING-ON-JORGE", waiting="esc-1.md"),
                 "claimed": self.claimed()}
        owner = {"TEMPO_OWNER": str(os.getpid())}  # a run that registered its session would show in the tables
        for name, d in cases.items():
            with self.subTest(name):
                before = self.everything(d)
                first, second = self.answer(d, env=owner), self.answer(d, env=owner)
                self.assertEqual(first, second)
                self.assertEqual(self.everything(d), before)


class Released(Base):
    """A task started by TEMPO 0.56.0, with its own scripts."""

    def setUp(self):
        super().setUp()
        repo, target = PLUGIN.parents[1], self.tmp / "released"
        target.mkdir()
        subprocess.run(["git", "-C", str(repo), "archive", "-o", str(target / "plugin.tar"), RELEASED, "plugins/tempo"],
                       check=True, capture_output=True)
        with tarfile.open(target / "plugin.tar") as tar:
            tar.extractall(target)
        self.old = target / "plugins" / "tempo" / "skills" / "orchestrator" / "scripts" / "tempo_state.py"

    def released(self, *args):
        r = subprocess.run([sys.executable, str(self.old), *map(str, args)], capture_output=True, text=True,
                           cwd=self.tmp / "repo")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_its_claim_and_its_task_are_answered_and_still_read(self):
        d = self.root / self.released("claim", self.root).split("TASK:")[1].split()[0]
        self.assertIn("ACTION: RUN init\n", self.answer(d))
        self.released("init", d, "--task", d.name, "--title", "Show the total", "--flow", "FEATURE",
                      "--base-branch", "develop", "--base-commit", "0000000")
        self.released("log", d, "TRIAGE", "task.md", "PASS", "--to", "SPEC", "--next", "Call architect")
        out = self.answer(d)
        for words in ("ACTION: READ section\n", "§3.6", '"Call architect"'):
            self.assertIn(words, out)
        self.assertIn("Show the total", self.released("show", d))

    def test_the_release_reads_a_task_with_a_brief(self):
        brief = self.tmp / "repo" / "brief.md"
        brief.write_text("x\n", encoding="utf-8")
        d = self.root / self.released("claim", self.root).split("TASK:")[1].split()[0]
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "init", str(d), "--task", d.name, "--title",
                            "Show the total", "--flow", "FEATURE", "--base-branch", "develop", "--base-commit", "0000000",
                            "--brief", str(brief)], capture_output=True, text=True, cwd=self.tmp / "repo")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.released("log", d, "TRIAGE", "task.md", "PASS", "--to", "SPEC", "--next", "Call architect")
        self.assertIn("Show the total", self.released("show", d))
        self.assertEqual(tempo_state.read_stored(d)["brief"], str(brief))


if __name__ == "__main__":
    unittest.main()
