"""Tests for tempo_next.py, which prints the one next action of a task from its stored state and writes nothing.

Run: python3 plugins/tempo/tests/run_tests.py test_next
"""
import json
import os
import re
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
import tempo_flow  # noqa: E402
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
        for words in ("§3.10", "§3.10 and §4", '"REVIEW round 2"'):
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
        self.assertIn("ACTION: AGENT triage\n", after)
        self.assertIn("references/plan.md 3.1", after)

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


    def test_the_same_answer_after_a_kill_at_each_moved_stage(self):
        for n, stage in enumerate(tempo_flow.STAGES, 1):
            for tid, agents in ((f"T-{n:03d}", {}), (f"T-{100 + n}", AGENTS)):
                with self.subTest(stage=stage, agents=bool(agents)):
                    d = self.task(tid, stage, lane="M", agents=agents, next=f"the step of {stage}")
                    self.kill_and_compare(d)
                    if agents and stage not in ("BUILD", "INTEGRATE"):  # beside those two, a step may go on
                        self.assertIn("ACTION: WAIT agents\n", self.answer(d))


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
        out = self.answer(d)  # no lane was recorded: the engine quotes the stored step and guesses nothing
        for words in ("ACTION: READ unplaced\n", '"Call architect"', "unknown fact(s): lane"):
            self.assertIn(words, out)
        self.released("set", d, "--lane", "L")
        self.assertIn("ACTION: AGENT architect\n", self.answer(d))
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


CARD = """# Task Card: T-001
Lane: M · Issued by: triage

## 1 Request
> Show the total

## 2 Terms
- Total: `src/total.py`

## 3 Classification
- Type: FEATURE
- Size: M
- Reason for size: two files, no new design, no data change
- Critical: NO

## 4 Clarity
- Target: the total. Status: PRESENT
- Outcome: the total is 2. Status: PRESENT
- DW-1: the total is 2
- Anchor: `src/total.py`. Status: PRESENT
- Check: NIL. Status: ARCHITECT WILL DRAFT
- Sources: NIL
- Design: NIL

## 5 Assumptions
- NIL

## 6 Questions for Jorge
NIL

## 7 Route
- Next stages: Search, Spec with its Work Orders, Build, Integrate, Review, QA, PR
- Spec gate: ONLY IF OPEN DECISIONS
"""

SPEC = """# Spec: T-001

## 1 Assumptions and open decisions
- Done-when map: DW-1 → AC-1

## 3 Acceptance criteria
- [AC-1] WHEN the total is read, the system shall give 2. Test: `test_total`. Live: NONE (docs: a constant)

## 8 State model
NIL
"""

WORK_ORDER = """# Work Order: T-001 / WO-01
Lane: M · Depends on: NIL · Worktree: TBD · Branch: TBD

## 1 Objective
Make the total 2.

## 2 Acceptance criteria
- [AC-1] WHEN the total is read, the system shall give 2. Test: `test_total`. Live: NONE (docs: a constant)

## 3 Scope
- IN: `src/total.py`
"""


REPORT = """# Work Report: T-001 / WO-01
Issued by: builder

## 1 Summary
- Result: PASS

## 5 Deviations
- NIL
"""


class Walk(Base):
    """AC-18's seeded walk: a lane M feature goes from TRIAGE to REVIEW by doing each step tempo_next.py prints. The
    session's own part is done as it would be: the agents' documents are written here, and the values that only the
    session holds fill the <placeholders>. Every command that runs is one that was printed."""

    def setUp(self):
        super().setUp()
        self.repo = self.root.parent
        self.env = {**os.environ, "TEMPO_CACHE": str(self.cache), "TEMPO_OWNER": "0", "TEMPO_NOTIFY": "0",
                    "TEMPO_SUBAGENTS": str(self.tmp / "none"), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull}
        self.env.pop("TEMPO_FLEET", None)
        self.git("init", "-q", "-b", "develop")
        (self.repo / ".gitignore").write_text(".tempo/\n")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "total.py").write_text("TOTAL = 1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")
        self.base = self.git("rev-parse", "HEAD")
        (self.root / "config.yaml").write_text("version: 1\ncommands:\n  typecheck: 'true'\n")
        self.env.update(TEMPO_LOCK_DIR=str(self.tmp / "locks"), TEMPO_HEAVY_MAX_LOAD="0")
        self.d = self.root / self.state("claim", self.root).split("TASK:")[1].split()[0]
        self.state("init", self.d, "--task", self.d.name, "--title", "Show the total", "--flow", "FEATURE",
                   "--mode", "FULL", "--base-branch", "develop", "--base-commit", self.base, "--task-branch", "feat/x")

    def git(self, *args, cwd=None):
        r = subprocess.run(["git", "-C", str(cwd or self.repo), *map(str, args)], capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.strip()

    def state(self, *args):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), *map(str, args)], capture_output=True,
                           text=True, env=self.env, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def run_printed(self, command, **fill):
        """Run a command as it was printed; `fill`: {placeholder without < >: the value the session holds}."""
        for hole, value in fill.items():
            command = command.replace(f"<{hole}>", value)
        words = shlex.split(command)
        if words[0] == "python3":
            words[0] = sys.executable
        r = subprocess.run(words, capture_output=True, text=True, env=self.env, cwd=self.repo)
        thin = "tempo_search.py" in command and r.returncode == 3
        self.assertTrue(r.returncode == 0 or thin, f"{command}\n{r.stdout}{r.stderr}")
        return r.stdout

    def commands(self, answer, verb=None):
        """The printed commands: a DO line or THEN that is one, and each command between backticks."""
        out = []
        for line in [*answer["do"], answer["then"]]:
            found = re.findall(r"`((?:python3|git|uv) [^`]*)`", line)
            if not found and line.startswith(("python3 ", "git ", "uv ")):
                found = [x for x in line.split(", then ") if x.startswith(("python3 ", "git ", "uv "))]
            out += found
        return [x for x in out if not verb or re.search(rf"\b{verb}\b", x)]

    def write(self, name, text):
        path = self.d / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_task_walks_from_triage_to_review(self):
        seen = []
        for _ in range(60):
            a = json.loads(self.answer(self.d, "--json", env=self.env))
            seen.append(f"{a['stage']} {a['action']}")
            if a["stage"] == "REVIEW":
                break
            self.act(a)
        if os.environ.get("WALK_DEBUG"):
            print("\n".join(seen), a, file=sys.stderr)
        self.assertEqual(a["stage"], "REVIEW", "\n".join(seen))

    def act(self, a):
        kind, _, step = a["action"].partition(" ")
        if step == "review-beside":  # the reviewers are stage 3.10's, not a step the engine prints: the run goes on
            for command in self.commands({"do": a["do"], "then": ""}):
                self.filled(command)
        elif kind == "AGENT":
            self.agents(a)
        elif kind == "JUDGE":
            self.judge(a, step)
        elif kind == "RUN":
            self.do_run(a, step)
        else:
            self.fail(f"the walk cannot do {a['action']}: {a}")

    def agents(self, a):
        """The prompts, the start, then each agent's work as it would leave it, then its end."""
        labels, branch = [], None
        for command in self.commands(a):
            if branch:
                command = command.replace("<branch>", branch)
            if "tempo_config.py names " in command:
                branch = re.search(r"work\S*\s*\W*(tempo/[\w./-]+)|(tempo/[\w./-]+)", self.filled(command))
                branch = branch[1] or branch[2]
            elif command.startswith(("git ", "uv ")) and "tempo_config.py setup" not in command:
                self.filled(command)
            elif "tempo_config.py setup" in command:
                for line in self.filled(command).splitlines():
                    subprocess.run(line, shell=True, check=True, env=self.env, cwd=self.repo, capture_output=True)
            elif "tempo_state.py wo " in command:
                self.filled(command)
            elif "tempo_prompt.py common" in command:
                missing = re.search(r"NOT SET: (.*)", self.filled(command))
                if missing:
                    self.filled(command + "".join(f" --set {shlex.quote(x.strip() + '=en')}"
                                                  for x in missing[1].split(",")))
            elif "tempo_prompt.py make" in command:
                self.filled(command)
            elif "tempo_state.py agent" in command and " start " in command:
                command = re.sub(r"'?([\w.-]+)=<(?:agent )?id>'?", r"\1=id-\1", command)
                labels = [x.split("=")[0] for x in shlex.split(command.split(" start ")[1])]
                self.filled(command)
        self.assertTrue(labels, a)
        for label in labels:
            self.work(label)
            self.state("agent", self.d, "done", f"id-{label}")

    def work(self, label):
        """What the agent `label` leaves behind."""
        if label == "triage":
            self.write("task.md", CARD)
        elif label == "architect":
            self.write("spec.md", SPEC)
            self.write("wo-01.md", WORK_ORDER)
        elif label == "builder-01":
            tree = self.repo / ".tempo" / "worktrees" / f"{self.d.name}-wo-01"
            (tree / "src" / "total.py").write_text("TOTAL = 2\n")
            self.git("commit", "-q", "-am", "feat: show the total", cwd=tree)
            self.write("report-01.md", REPORT)
        else:
            self.fail(f"the walk has no agent {label}")

    def do_run(self, a, step):
        """Every command of DO, then those of THEN. No remote is there: a fetch, what compares with it and the rebase
        it could lead to are left out, as is what only an `INTEGRATE: AGENT` calls for."""
        head = None
        done = self.commands({"do": a["do"], "then": ""})
        for command in done:
            if "origin" in command or "--kind REBASE" in command or command.endswith(" names"):  # names: what options take
                continue
            found = re.search(r"\bHEAD: ([0-9a-f]{7,40})", self.filled(command))
            head = found[1] if found else head
        for command in self.commands({"do": [], "then": a["then"].split("On INTEGRATE")[0]}):
            if " judge " in command:
                self.judge(a, step)
            elif command not in done:
                self.filled(command.replace("<H>", head or "<H>"))

    def filled(self, command):
        """Run a printed command with each value the session would hold put in place of its <placeholder>."""
        return self.run_printed(re.sub(r"<[^<>]+>", "x", command))

    def judge(self, a, step):
        """Record the judgement that THEN asks for."""
        command = self.commands({"do": [], "then": a["then"]}, "judge")[0].split(", ")[0].split("; ")[0]
        name = shlex.split(command)[4].split(":")[0]
        choice = {"search": "found", "external": "no", "plan": "ok", "scope": "pass", "drift": "none"}[name]
        # the two modules quote their placeholders differently
        self.filled(re.sub(r"'?<[^<>'\"]*\|[^<>'\"]*>'?", choice, command).replace("<reason>", "seen"))
