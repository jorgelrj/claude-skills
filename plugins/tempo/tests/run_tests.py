#!/usr/bin/env python3
"""Run TEMPO's tests in parallel, with the standard library only (macOS, Linux, Windows).

    python3 plugins/tempo/tests/run_tests.py                 every test
    python3 plugins/tempo/tests/run_tests.py --changed       the tests that match what changed since origin/develop
    python3 plugins/tempo/tests/run_tests.py test_state ...  these files only
    python3 plugins/tempo/tests/run_tests.py --part 2/3      the second of three parts; each file is in exactly one
                                                             part

Each job is one test file, or one slice of a slow file, in its own process with its own HOME, TEMPO_CACHE,
TEMPO_LOCK_DIR and temp folder. The tests are the ones `python -m unittest discover -s tests` loads. The exit code is
not 0 when a test fails, a job crashes or times out, the jobs did not between them load every test, tests are skipped
because a Python package is missing, or a test reads a prompt or doc file and FAST does not name it. A run that is
stopped (Ctrl-C, SIGTERM, SIGHUP) ends its jobs and exits 130. On a Python whose SQLite has the WAL-reset bug the store
cannot be tested: it starts no job, prints the command that runs the tests and exits 2.
"""
import argparse
import ast
import collections
import concurrent.futures
import importlib.util
import json
import os
import re
import shutil
import signal
import site
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
PLUGIN = TESTS.parent
UV_COMMAND = "uv run --with pyyaml --with jsonschema python plugins/tempo/tests/run_tests.py"  # docs/install.md

# Slow files run as this many slices; every other file is one job. Slowest first: the order they are started in. A
# file missing here still runs.
SLICES = {"test_fleet": 8, "test_state": 6, "test_notify": 4, "test_stale": 4, "test_config": 3, "test_store": 6,
          "test_campaign": 4, "test_branches": 3, "test_docs": 3, "test_run": 2, "test_notify_install": 2,
          "test_integrate": 2, "test_fleet_scope": 2, "test_ci": 3}

# A skip with one of these words means a package is missing, not that this machine cannot do what the test checks.
MISSING_PACKAGE = re.compile(r"pyyaml|jsonschema|cannot be imported", re.I)

# What a change to a prompt or a doc can break: whole files, classes or single tests. A full run fails when a test
# opens such a file itself and is not listed here (a script the test starts is not watched). A file read at import or in
# setUpModule needs the whole file listed; one read in setUpClass, the whole class.
FAST = (
    "test_agent_scratch_rule", "test_agents", "test_brief_source_text", "test_browser_profile_rule_repro", "test_check_doc", "test_docs_reference", "test_next", "test_pr_blockers",
    "test_prompt", "test_relay_wiring", "test_replay", "test_replay_explained", "test_reorient", "test_repro_guard", "test_repro_rules",
    "test_skill_refs", "test_stale_commands",
    "test_brief.Brief.test_the_command_runs_the_script_without_the_orchestrator",
    "test_run_tests.Affected",
    "test_guard_push.GhStack.test_the_safety_row_names_the_gh_stack_pushes",
    "test_campaign.Docs",
    "test_config.Config.test_init_covers_every_schema_key_in_its_table",
    "test_config.Config.test_the_exclude_step_is_a_command_in_every_caller",
    "test_config.Config.test_triage_and_orchestrator_never_skip_a_ticket_body_silently",
    "test_config.Notify.test_mention_is_described_as_a_member_id",
    "test_config.Notify.test_no_criterion_tags_in_the_files_this_part_ships",
    "test_fast_lane.Routes", "test_fast_lane.Criteria.test_the_documented_command_runs_from_the_main_checkout",
    "test_findings.Merge.test_the_raw_files_of_an_older_round_have_a_way_on",
    "test_docs.OfferText", "test_docs.StampConflictText", "test_docs.Templates",
    "test_fleet.Backend.test_a_fleet_worker_text_never_opens_the_dialog",
    "test_fleet.Backend.test_resume_reads_a_retry_note_as_no_answer",
    "test_fleet.Backend.test_resume_reads_marked_words_as_the_answer",
    "test_fleet.Backend.test_the_dialog_question_itself_holds_the_waiting_line_and_the_recommendation",
    "test_fleet.StateMachine.test_a_resume_routes_the_words_to_a_waiting_task_at_every_level",
    "test_fleet.Backend.test_resume_reshow_names_the_dialog_for_a_non_fleet_session",
    "test_fleet.Backend.test_resume_reshow_states_the_order_message_then_dialog_then_end",
    "test_fleet.Backend.test_the_escalation_step_and_the_resume_reshow_exclude_fleet_workers_from_the_dialog",
    "test_fleet.Wiring",
    "test_fleet_scope.FleetScope.test_campaign_step_10_says_where_to_read_a_node",
    "test_fleet_scope.FleetScope.test_onto_reads_a_workspace_worker_from_its_root",
    "test_fleet_scope.FleetScope.test_the_fleet_command_states_the_scope",
    "test_fleet_windows.UvToolRun.test_nothing_in_the_folder_runs",
    "test_fleet_windows_repro.FleetOnWindows.test_no_printed_or_documented_command_needs_python3_on_path",
    "test_guard_stdin.AgentRule", "test_run.Quiet", "test_ticket.LedgerTrigger", "test_ticket.SubTaskCardsRule",
)


def affected(version):
    """Whether this SQLite may not open the store, by the rule the store itself uses."""
    path = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_python.py"
    spec = importlib.util.spec_from_file_location("tempo_python", path)
    rule = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rule)
    return rule.affected(version)


def listed(test_id, selectors):
    return any(test_id == s or test_id.startswith(s + ".") for s in selectors)


def prompt_only(path):
    """Is this repo path a prompt or a doc of TEMPO? Anything not recognised here means: run every test. A template is
    not one: scripts read the templates and check documents against them."""
    parts = path.split("/")
    if parts[:2] != ["plugins", "tempo"] or not path.endswith(".md") or ".." in parts or "templates" in parts:
        return False
    rest = parts[2:]
    return rest in (["README.md"], ["CHANGELOG.md"]) or (len(rest) > 1 and rest[0] in ("agents", "commands", "docs", "modes", "skills"))


def changed_paths(base):
    """Every repo path that differs from the merge base with `base`: committed, staged, unstaged and untracked. A
    rename counts as both of its paths. None when git cannot say."""
    def git(*args):
        r = subprocess.run(["git", "-C", str(PLUGIN), *args], capture_output=True, check=True)
        return r.stdout.decode("utf-8", "surrogateescape")

    try:
        root = git("rev-parse", "--show-toplevel").strip()
        fork = git("merge-base", base, "HEAD").strip()
        out = git("-C", root, "diff", "--name-only", "--no-renames", "-z", fork)
        out += git("-C", root, "ls-files", "--others", "--exclude-standard", "-z")
    except (OSError, subprocess.CalledProcessError):
        return None
    return sorted({p for p in out.split("\0") if p})


def _script_files():
    """Map script stem -> Path for every TEMPO Python script outside tests/."""
    return {p.stem: p for p in sorted(PLUGIN.rglob("*.py")) if "tests" not in p.relative_to(PLUGIN).parts}


def _top_imports(path, script_names):
    """Module stems imported at top level (including module-level if/try blocks, not inside def/class)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return set()
    deps = set()

    def walk_body(stmts):
        for node in stmts:
            if isinstance(node, ast.Import):
                for a in node.names:
                    n = a.name.split(".")[0]
                    if n in script_names:
                        deps.add(n)
            elif isinstance(node, ast.ImportFrom) and node.module:
                n = node.module.split(".")[0]
                if n in script_names:
                    deps.add(n)
            elif isinstance(node, (ast.If, ast.Try)):
                for attr in ("body", "orelse", "finalbody"):
                    if hasattr(node, attr):
                        walk_body(getattr(node, attr))
                for h in getattr(node, "handlers", ()):
                    walk_body(h.body)

    walk_body(tree.body)
    deps.discard(path.stem)
    return deps


def _imports(path, names):
    """The modules of `names` that `path` imports, at any level: an import inside a function counts too."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return set()
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return (found & set(names)) - {path.stem}


def _script_refs(path, script_names):
    """All TEMPO script stems imported by `path` or named as `<stem>.py` in a string constant in `path`."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return set()
    deps = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                n = a.name.split(".")[0]
                if n in script_names:
                    deps.add(n)
        elif isinstance(node, ast.ImportFrom) and node.module:
            n = node.module.split(".")[0]
            if n in script_names:
                deps.add(n)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for name in script_names:
                if f"{name}.py" in node.value:
                    deps.add(name)
    return deps


def script_tests(script_stems):
    """Test module stems affected by changing `script_stems`, or None if any changed script matches no test file."""
    scripts = _script_files()
    script_names = set(scripts)
    if not script_stems:
        return []
    unknown = set(script_stems) - script_names
    if unknown:
        return None
    s_deps = {name: _top_imports(path, script_names) for name, path in scripts.items()}
    test_files = sorted(TESTS.glob("test*.py"))
    helpers = {p.stem for p in TESTS.glob("*.py")}
    helper_cache = {}
    t_refs = {}
    for t in test_files:
        refs = _script_refs(t, script_names)
        for hname in _imports(t, helpers):
            if hname not in helper_cache:
                helper_cache[hname] = _script_refs(TESTS / f"{hname}.py", script_names)
            refs |= helper_cache[hname]
        t_refs[t.stem] = refs
    # An import inside a function is followed one step from the changed script, and not through a script that more than
    # half of the test files use (tempo_state): almost every change would then pick almost every test.
    hubs = {s for s in script_names if 2 * sum(s in refs for refs in t_refs.values()) > len(t_refs)}
    inside = {name: _imports(path, script_names) for name, path in scripts.items() if name not in hubs}

    selected = set()
    for stem in script_stems:
        affected = {stem} | {s for s, deps in inside.items() if stem in deps}
        changed = True
        while changed:
            changed = False
            for s, deps in s_deps.items():
                if s not in affected and (deps & affected):
                    affected.add(s)
                    changed = True
        matched = {t for t, refs in t_refs.items() if refs & affected}
        if not matched:
            return None
        selected |= matched
    return sorted(selected)


def pick(base):
    """The tests to run for the changes since `base`: `(selectors, fast_mode, reason)`.
    `selectors` is None for every test; with `fast_mode` True it holds `FAST` selectors; with `fast_mode` False it
    holds full test module stems to run."""
    paths = changed_paths(base)
    if paths is None:
        return None, False, f"every test: git cannot list the changes against {base}"
    if not paths:
        return None, False, f"every test: nothing changed against {base}"
    if all(prompt_only(p) for p in paths):
        return FAST, True, f"the prompt and doc tests only: all {len(paths)} changed paths are prompt or doc files"

    need_fast = False
    selected_modules = set()
    changed_scripts = set()
    for p in paths:
        if prompt_only(p):
            need_fast = True
            continue
        parts = p.split("/")
        if len(parts) == 4 and parts[:3] == ["plugins", "tempo", "tests"] and parts[3].startswith("test") and parts[3].endswith(".py"):
            stem = Path(parts[3]).stem
            selected_modules.add(stem)
            selected_modules.update(t.stem for t in TESTS.glob("test*.py") if _imports(t, {stem}))
            continue
        if parts[:2] == ["plugins", "tempo"] and p.endswith(".py") and ".." not in parts and "tests" not in parts[2:]:
            changed_scripts.add(Path(p).stem)
            continue
        return None, False, f"every test: {p} is not a prompt, doc, script or test file"

    if changed_scripts:
        matched = script_tests(sorted(changed_scripts))
        if matched is None:
            return None, False, f"every test: a changed script ({', '.join(sorted(changed_scripts))}) has no matching test file"
        selected_modules.update(matched)
    if need_fast:
        selected_modules.update(s.split(".")[0] for s in FAST)
    modules = sorted(selected_modules)
    return modules, False, f"{len(modules)} matching test file(s) for {len(paths)} changed path(s)"


def flatten(suite):
    for t in suite:
        yield from flatten(t) if isinstance(t, unittest.TestSuite) else [t]


def watch_reads(current, found):
    """Add to `found` whatever opens a prompt or doc file and is not in FAST: `current` names it, as a running test, the
    class being set up, or the file being imported."""
    root = os.path.realpath(PLUGIN)

    def hook(event, args):
        if event != "open" or not args or not isinstance(args[0], str) or not args[0].endswith(".md"):
            return
        path = os.path.realpath(args[0])
        if not path.startswith(root + os.sep):
            return
        rel = path[len(root) + 1:].replace(os.sep, "/")
        if prompt_only(f"plugins/tempo/{rel}") and not listed(current[0], FAST):
            found.add(f"{current[0]} reads {rel}")

    sys.addaudithook(hook)


def name_setup(cls, current):
    """Have `current` name the class while its setUpClass runs, not the test that ran before it."""
    setup = cls.setUpClass.__func__

    def set_up(c):
        current[0] = f"{c.__module__}.{c.__qualname__}"
        setup(c)

    cls.setUpClass = classmethod(set_up)


def worker(module, index, count, out, fast):
    """Run slice `index` of `count` of one test file, or with `fast` its tests in FAST, and write what happened."""
    sys.path[:0] = [str(TESTS), str(PLUGIN)]  # as `python -m unittest discover -s tests` from the plugin folder
    current, unlisted = [module], set()

    class Result(unittest.TextTestResult):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.times = []
            self._started = None

        def startTest(self, test):
            current[0] = test.id()
            self._started = time.monotonic()
            super().startTest(test)

        def stopTest(self, test):
            if self._started is not None:
                self.times.append([test.id(), time.monotonic() - self._started])
                self._started = None
            super().stopTest(test)

    watch_reads(current, unlisted)
    tests = list(flatten(unittest.defaultTestLoader.discover(str(TESTS), pattern=f"{module}.py")))
    unmatched = []
    if fast:
        mine_of = [s for s in FAST if s.split(".")[0] == module]
        unmatched = [s for s in mine_of if not any(listed(t.id(), [s]) for t in tests)]
        tests = [t for t in tests if t.id().startswith("unittest.loader.") or listed(t.id(), mine_of)]
    mine = tests[index::count]
    for cls in {type(t) for t in mine}:
        name_setup(cls, current)
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(unittest.TestSuite(mine))
    bad = [("ERROR", t.id(), tb) for t, tb in result.errors] + [("FAIL", t.id(), tb) for t, tb in result.failures]
    bad += [("UNEXPECTED SUCCESS", t.id(), "") for t in result.unexpectedSuccesses]
    bad += [("FAST", s, "names no test: fix FAST in run_tests.py") for s in unmatched]
    bad += [("FAST", s, "a prompt or doc change can break it: add it to FAST in run_tests.py") for s in sorted(unlisted)]
    Path(out).write_text(json.dumps({"loaded": len(tests), "selected": len(mine), "run": result.testsRun,
                                     "skipped": [why for _, why in result.skipped], "bad": bad,
                                     "times": result.times}), encoding="utf-8")
    return 1 if bad else 0


def kill_tree(proc):
    """End a job's process and what it started: only processes this run owns."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    proc.wait()


def job_mark(folder):
    """The variable that only one job's processes carry. Its name is the job's own, so a runner that a test starts inside
    a job adds its mark to the outer one and does not replace it."""
    return "TEMPO_TEST_JOB_" + re.sub(r"\W", "_", f"{folder.parent.name}_{folder.name}"), str(folder)


def ps_lines(*flags):
    """{pid: what ps shows for it}."""
    args = ["ps", "-axww", *flags, "-o", "pid=,command="]
    out = subprocess.run(args, capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
    return {int(pid): rest for pid, _, rest in (x.strip().partition(" ") for x in out.splitlines()) if pid.isdigit()}


def marked(folder):
    """The pids of the processes that have this job's mark in their environment. A command line, a working folder or
    another variable that mentions the job's folder does not count. None on Windows, which does not show environments;
    macOS does not show those of its own protected programs."""
    name, value = job_mark(folder)
    found = []
    if os.name == "nt":
        return found
    if os.path.isdir("/proc/self"):
        entry = os.fsencode(f"{name}={value}")
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    if entry in Path("/proc", pid, "environ").read_bytes().split(b"\0"):
                        found.append(int(pid))
                except OSError:
                    pass
    else:
        # `ps -E` prints the command line and then the environment: what follows the command line is the environment
        token = re.compile(r"(?:^| )" + re.escape(f"{name}={value}") + r"(?= |$)")
        try:
            commands, both = ps_lines(), ps_lines("-E")
        except (OSError, subprocess.TimeoutExpired):
            return found
        for pid, line in both.items():
            command = commands.get(pid)
            if command is not None and line.startswith(command) and token.search(line[len(command):]):
                found.append(pid)
    return [p for p in found if p != os.getpid()]


def sweep(folder):
    """End what a job left behind, the processes that left its group included (Ctrl-C and kill_tree miss those)."""
    for _ in range(5):  # again for one that was being started while we looked
        pids = marked(folder)
        if not pids:
            return
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.05)


def stop_on_signals():
    """Make SIGTERM, SIGHUP and SIGBREAK stop the run as Ctrl-C does. Jobs have process groups of their own, so a signal
    to this one alone would leave them running with nothing to enforce their timeout."""
    found = [getattr(signal, n) for n in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)]
    found = [s for s in found if signal.getsignal(s) != signal.SIG_IGN]  # nohup stays nohup

    def stop(*_):
        for s in found:
            signal.signal(s, signal.SIG_IGN)  # a second one must not cut the cleanup short
        raise KeyboardInterrupt

    for s in found:
        signal.signal(s, stop)


def from_home():
    """uv and `pip --user` keep their packages under HOME: name them before a job gets a HOME of its own."""
    found = {"PYTHONUSERBASE": os.environ.get("PYTHONUSERBASE") or site.getuserbase()}
    for var, args in (("UV_CACHE_DIR", ["cache", "dir"]), ("UV_PYTHON_INSTALL_DIR", ["python", "dir"])):
        if os.environ.get(var) or not shutil.which("uv"):
            continue
        r = subprocess.run(["uv", *args], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            found[var] = r.stdout.strip()
    return found


def build_uv_scripts(root, shared):
    """Build uv's environment of each script that names its own packages, before the jobs start. uv keeps its lock in
    TMPDIR: the jobs share uv's cache but each has a temp folder of its own, so in an empty cache they broke each
    other's build. A build that fails is said and changes nothing else: the tests that need it show what it does."""
    if not shutil.which("uv"):
        return
    env = {**os.environ, **shared, "HOME": str(root), "USERPROFILE": str(root)}  # TMPDIR stays: runs side by side lock
    for script in sorted(PLUGIN.rglob("*.py")):
        try:
            lines = script.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:  # an editor's dangling link, a folder named like a script
            continue
        if "# /// script" not in lines:
            continue
        try:
            r = subprocess.run(["uv", "sync", "--quiet", "--script", str(script)], cwd=str(PLUGIN), env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=120)
            why = (r.stderr.strip() or f"exit {r.returncode}") if r.returncode else None
        except (OSError, subprocess.TimeoutExpired) as e:
            why = str(e)
        if why:
            print(f"run_tests: uv did not build the environment of {script.name}, the tests go on: {why}", flush=True)


def under_tempo(folder):
    """The folder at or above `folder` that holds a `.tempo/`, None for none. TEMPO's import climbs from the working
    folder to the nearest one and deletes the old files it finds, so no job may start below one."""
    folder = Path(folder).resolve()
    return next((p for p in (folder, *folder.parents) if (p / ".tempo").is_dir()), None)


def run_job(job, root, shared, timeout, running, stopping, fast):
    module, index, count = job
    d = root / f"{module[5:]}-{index}"
    for sub in ("home", "cache", "tmp", "locks", "cwd"):
        (d / sub).mkdir(parents=True)
    env = {**os.environ, **shared, **dict([job_mark(d)]), "HOME": str(d / "home"), "USERPROFILE": str(d / "home"),
           "TEMPO_CACHE": str(d / "cache"), "TEMPO_LOCK_DIR": str(d / "locks"), "TEMPO_NOTIFY": "0",
           "TEMPO_MACHINE_FILE": str(d / "home" / ".config" / "tempo" / "machine.json"),
           "TMPDIR": str(d / "tmp"), "TEMP": str(d / "tmp"), "TMP": str(d / "tmp")}
    # the caller's own would lead a job to its real files (the session id: to its transcripts; TEMPO_SLOT: its runs
    # would take no slot)
    for name in ("XDG_CONFIG_HOME", "TEMPO_CHECKOUT_STORE", "CLAUDE_CODE_SESSION_ID", "TEMPO_SLOT"):
        env.pop(name, None)
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    started, timed_out = time.monotonic(), False
    if stopping.is_set():
        return None
    with open(d / "log.txt", "wb") as log:  # a file, not a pipe: a process a test leaves behind cannot hold us open
        proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker", module, str(index),
                                 str(count), str(d / "result.json"), *(["fast"] if fast else [])], cwd=str(d / "cwd"), env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **group)
        running.add(proc)
        try:
            if stopping.is_set():
                kill_tree(proc)
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
        finally:
            running.discard(proc)
    sweep(d)
    try:
        result = json.loads((d / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = None
    problem = None
    if timed_out:
        problem = f"TIMEOUT after {timeout}s"
    elif result is None:
        problem = f"CRASH: exit {proc.returncode} and no result"
    elif proc.returncode != (1 if result["bad"] else 0):
        problem = f"CRASH: exit {proc.returncode} after its result"
    elif result["run"] < result["selected"] and not (result["bad"] or result["skipped"]):
        problem = f"ran {result['run']} of {result['selected']} tests"
    return {"job": job, "dir": d, "seconds": time.monotonic() - started, "result": result, "problem": problem}


def label(job):
    module, index, count = job
    return module if count == 1 else f"{module} [{index + 1}/{count}]"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):  # a console that cannot print a character must not lose a failure
        stream.reconfigure(errors="replace")
    if argv[:1] == ["--worker"]:
        return worker(argv[1], int(argv[2]), int(argv[3]), argv[4], argv[5:] == ["fast"])
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*", help="test files to run (test_state or test_state.py); default: all")
    ap.add_argument("--changed", nargs="?", const="origin/develop", metavar="BASE",
                    help="pick the files from what changed since BASE (default origin/develop)")
    ap.add_argument("--part", metavar="K/N", help="run part K of N of the files; not with --changed")
    ap.add_argument("-j", "--jobs", type=int, default=max(2, min(8, os.cpu_count() or 2)), help="processes at once")
    ap.add_argument("--timeout", type=int, default=900, help="seconds one job may take")
    ap.add_argument("--slow", type=int, default=10, metavar="N", help="show the N slowest tests (default 10; 0 hides)")
    ap.add_argument("--timings", action="store_true", help="print seconds for every test, slowest first")
    ap.add_argument("--timings-json", metavar="PATH", help="write per-test timings JSON to PATH")
    ap.add_argument("--list", action="store_true", help="say which files would run, and run nothing")
    a = ap.parse_args(argv)
    if affected(sqlite3.sqlite_version_info):
        print(f"run_tests: this Python's SQLite {sqlite3.sqlite_version_info[0]}.{sqlite3.sqlite_version_info[1]}."
              f"{sqlite3.sqlite_version_info[2]} has the WAL-reset bug. Run:\n{UV_COMMAND}", file=sys.stderr)
        return 2

    every = sorted(p.stem for p in TESTS.glob("test*.py"))
    nested = [p for p in TESTS.rglob("test*.py") if p.parent != TESTS]
    if nested:  # discover would load a package's tests and this runner would not
        print(f"run_tests: test files in a subfolder are not supported: {nested[0]}", file=sys.stderr)
        return 2
    fast = False
    names = [Path(f).stem for f in a.files]
    unknown = sorted(set(names) - set(every))
    if unknown:
        ap.error(f"no such test file: {', '.join(unknown)}")
    if names and a.changed:
        ap.error("give files or --changed, not both")
    if a.part is not None:
        m = re.fullmatch(r"(\d+)/(\d+)", a.part)
        k, n = (int(x) for x in m.groups()) if m else (0, 0)
        if not 1 <= k <= n:
            ap.error(f"--part takes K/N with 1 <= K <= N, not {a.part!r}")
        if a.changed:
            ap.error("give --part or --changed, not both")
    if a.changed:
        chosen, fast, why = pick(a.changed)
        print(f"run_tests: {why}", flush=True)
        names = [s.split(".")[0] for s in chosen] if chosen is not None else every
    names = sorted(set(names)) or every
    order = list(SLICES)

    def rank(name):
        return order.index(name) if name in order else len(order)

    if a.part is not None:  # dealt out in SLICES order, so the slow files are spread; a file is never cut in two
        names = sorted(sorted(names, key=lambda m: (rank(m), m))[k - 1::n])
        if not names:
            ap.error(f"part {a.part} holds no file")
    if a.list:
        print("\n".join(FAST if fast else names))
        return 0

    slices = {} if fast else SLICES
    jobs = [(m, i, slices.get(m, 1)) for m in names for i in range(slices.get(m, 1))]
    jobs.sort(key=lambda j: rank(j[0]))
    stop_on_signals()
    running, stopping, done, futures, root, pool = set(), threading.Event(), [], [], None, None
    try:
        holder = under_tempo(tempfile.gettempdir())
        if holder:
            print(f"run_tests: the temp folder lies below {holder}, which holds a .tempo folder that the tests could "
                  "reach: set TMPDIR to a folder outside it", flush=True)
            return 2
        root = Path(tempfile.mkdtemp(prefix="tt-")).resolve()
        shared = from_home()
        started = time.monotonic()
        print(f"run_tests: {len(names)} files in {len(jobs)} jobs, {a.jobs} at once", flush=True)
        build_uv_scripts(root, shared)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs)
        for j in jobs:
            futures.append(pool.submit(run_job, j, root, shared, a.timeout, running, stopping, fast))
        left = set(futures)
        while left:  # in short waits: a signal another thread received is seen only when this one wakes
            ended, left = concurrent.futures.wait(left, timeout=0.2, return_when=concurrent.futures.FIRST_COMPLETED)
            for f in ended:
                r = f.result()
                done.append(r)
                ok = not r["problem"] and not r["result"]["bad"]
                count = r["result"]["run"] if r["result"] else "?"
                print(f"{'ok  ' if ok else 'FAIL'} {label(r['job'])}: {count} tests, {r['seconds']:.1f}s", flush=True)
    except BaseException as e:
        stopping.set()
        for f in futures:
            f.cancel()
        for proc in list(running):
            kill_tree(proc)
        if pool:
            pool.shutdown()  # each job's thread sweeps what that job left behind
        if root:
            shutil.rmtree(root, ignore_errors=True)
        if not isinstance(e, KeyboardInterrupt):
            raise
        print("run_tests: stopped", file=sys.stderr)
        return 130
    pool.shutdown()

    total = failed = 0
    loaded, selected = {}, {}
    all_times = []
    for r in sorted(done, key=lambda r: r["job"]):
        module, res = r["job"][0], r["result"]
        if res:
            total += res["run"]
            all_times.extend(res.get("times", []))
            loaded.setdefault(module, set()).add(res["loaded"])
            selected[module] = selected.get(module, 0) + res["selected"]
            for kind, test, trace in res["bad"]:
                failed += 1
                print(f"\n{'=' * 70}\n{kind}: {test}\n{'-' * 70}\n{trace}")
        if r["problem"]:
            failed += 1
            tail = (r["dir"] / "log.txt").read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
            print(f"\n{'=' * 70}\n{label(r['job'])}: {r['problem']}\n{'-' * 70}\n" + "\n".join(tail))
    broken = {r["job"][0] for r in done if not r["result"]}
    for module in sorted(set(loaded) - broken):
        if loaded[module] != {selected[module]}:
            failed += 1
            print(f"\n{module}: its slices ran {selected[module]} tests, the file holds {sorted(loaded[module])}")

    reasons = collections.Counter(why for r in done if r["result"] for why in r["result"]["skipped"])
    skipped = sum(reasons.values())
    if skipped:
        print()
        for why, n in reasons.most_common():
            print(f"{n} skipped: {why}")
    missing = sum(n for why, n in reasons.items() if MISSING_PACKAGE.search(why))
    if missing:
        failed += 1
        print(f"\nMISSING DEPENDENCY: {missing} tests did not run for want of a Python package; the skip reasons above say "
              "why. They need PyYAML and jsonschema: uv fetches both, or `pip install pyyaml jsonschema`.")
    all_times.sort(key=lambda item: (-item[1], item[0]))
    summed = sum(s for _, s in all_times)
    wall = time.monotonic() - started
    if a.timings_json:
        Path(a.timings_json).write_text(json.dumps({"wall": wall, "summed": summed, "tests": all_times}, indent=2),
                                        encoding="utf-8")
    if all_times and (a.timings or a.slow > 0):
        shown = all_times if a.timings else all_times[:a.slow]
        print(f"\n{'All' if a.timings else f'Slowest {len(shown)}'} tests:")
        for tid, secs in shown:
            print(f"  {secs:6.2f}s  {tid}")
    print(f"\nRan {total} tests in {wall:.1f}s ({summed:.1f}s summed): "
          f"{f'FAILED ({failed} problems)' if failed else 'OK'}, {skipped} skipped")
    if failed:
        print(f"logs: {root}")
    else:
        shutil.rmtree(root, ignore_errors=True)
    sys.stdout.flush()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
