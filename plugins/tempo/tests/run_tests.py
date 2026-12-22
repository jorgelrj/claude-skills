#!/usr/bin/env python3
"""Run TEMPO's tests in parallel, with the standard library only (macOS, Linux, Windows).

    python3 plugins/tempo/tests/run_tests.py                 every test
    python3 plugins/tempo/tests/run_tests.py --changed       the prompt and doc tests if only prompt or doc files
                                                             changed since origin/develop, else every test
    python3 plugins/tempo/tests/run_tests.py test_state ...  these files only

Each job is one test file, or one slice of a slow file, in its own process with its own HOME, TEMPO_CACHE,
TEMPO_LOCK_DIR and temp folder. The tests are the ones `python -m unittest discover -s tests` loads. The exit code is
not 0 when a test fails, a job crashes or times out, the jobs did not between them load every test, or a test reads a
prompt or doc file and FAST does not name it.
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
PLUGIN = TESTS.parent

# Slow files run as this many slices; every other file is one job. Slowest first: the order they are started in. A
# file missing here still runs.
SLICES = {"test_fleet": 8, "test_state": 6, "test_notify": 4, "test_stale": 4, "test_config": 3, "test_campaign": 4,
          "test_branches": 3, "test_docs": 3, "test_run": 2, "test_notify_install": 2, "test_integrate": 2,
          "test_fleet_scope": 2, "test_ci": 1}

# What a change to a prompt or a doc can break: whole files, classes or single tests. A full run fails when a test
# opens such a file itself and is not listed here (a script the test starts is not watched).
FAST = (
    "test_agent_scratch_rule", "test_agents", "test_check_doc", "test_docs_reference", "test_pr_blockers",
    "test_prompt", "test_reorient", "test_repro_guard", "test_repro_rules", "test_stale_commands",
    "test_campaign.Docs",
    "test_config.Config.test_init_covers_every_schema_key_in_its_table",
    "test_config.Config.test_the_exclude_step_is_a_command_in_every_caller",
    "test_config.Config.test_triage_and_orchestrator_never_skip_a_ticket_body_silently",
    "test_config.Notify.test_mention_is_described_as_a_member_id",
    "test_config.Notify.test_no_criterion_tags_in_the_files_this_part_ships",
    "test_docs.OfferText", "test_docs.StampConflictText", "test_docs.Templates",
    "test_fleet.Backend.test_a_fleet_worker_text_never_opens_the_dialog",
    "test_fleet.Backend.test_resume_reads_a_retry_note_as_no_answer",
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


def listed(test_id, selectors):
    return any(test_id == s or test_id.startswith(s + ".") for s in selectors)


def prompt_only(path):
    """Is this repo path a prompt or a doc of TEMPO? Anything not recognised here means: run every test. A template is
    not one: scripts read the templates and check documents against them."""
    parts = path.split("/")
    if parts[:2] != ["plugins", "tempo"] or not path.endswith(".md") or ".." in parts or "templates" in parts:
        return False
    rest = parts[2:]
    return rest in (["README.md"], ["CHANGELOG.md"]) or (len(rest) > 1 and rest[0] in ("agents", "commands", "docs", "skills"))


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


def pick(base):
    """The tests to run for the changes since `base` (None: all of them), and the line that says why."""
    paths = changed_paths(base)
    if paths is None:
        return None, f"every test: git cannot list the changes against {base}"
    if not paths:
        return None, f"every test: nothing changed against {base}"
    other = [p for p in paths if not prompt_only(p)]
    if other:
        return None, f"every test: {other[0]} is not a prompt or doc file ({len(other)} of {len(paths)} paths)"
    return FAST, f"the prompt and doc tests only: all {len(paths)} changed paths are prompt or doc files"


def flatten(suite):
    for t in suite:
        yield from flatten(t) if isinstance(t, unittest.TestSuite) else [t]


def watch_reads(current, found):
    """Add to `found` each running test (or the import of a file) that opens a prompt or doc file and is not in FAST."""
    root = os.path.realpath(PLUGIN)

    def hook(event, args):
        if event != "open" or not args or not isinstance(args[0], str) or not args[0].endswith(".md"):
            return
        path = os.path.realpath(args[0])
        if not path.startswith(root + os.sep):
            return
        rel = path[len(root) + 1:].replace(os.sep, "/")
        name = current[0]
        known = listed(name, FAST) or (name == current[1] and any(s.split(".")[0] == name for s in FAST))
        if prompt_only(f"plugins/tempo/{rel}") and not known:
            found.add(f"{name} reads {rel}")

    sys.addaudithook(hook)


def worker(module, index, count, out, fast):
    """Run slice `index` of `count` of one test file, or with `fast` its tests in FAST, and write what happened."""
    sys.path[:0] = [str(TESTS), str(PLUGIN)]  # as `python -m unittest discover -s tests` from the plugin folder
    current, unlisted = [module, module], set()

    class Result(unittest.TextTestResult):
        def startTest(self, test):
            current[0] = test.id()
            super().startTest(test)

    watch_reads(current, unlisted)
    tests = list(flatten(unittest.defaultTestLoader.discover(str(TESTS), pattern=f"{module}.py")))
    unmatched = []
    if fast:
        mine_of = [s for s in FAST if s.split(".")[0] == module]
        unmatched = [s for s in mine_of if not any(listed(t.id(), [s]) for t in tests)]
        tests = [t for t in tests if t.id().startswith("unittest.loader.") or listed(t.id(), mine_of)]
    mine = tests[index::count]
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(unittest.TestSuite(mine))
    bad = [("ERROR", t.id(), tb) for t, tb in result.errors] + [("FAIL", t.id(), tb) for t, tb in result.failures]
    bad += [("UNEXPECTED SUCCESS", t.id(), "") for t in result.unexpectedSuccesses]
    bad += [("FAST", s, "names no test: fix FAST in run_tests.py") for s in unmatched]
    bad += [("FAST", s, "a prompt or doc change can break it: add it to FAST in run_tests.py") for s in sorted(unlisted)]
    Path(out).write_text(json.dumps({"loaded": len(tests), "selected": len(mine), "run": result.testsRun,
                                     "skipped": len(result.skipped), "bad": bad}), encoding="utf-8")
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


def uv_dirs():
    """uv keeps its packages under HOME: name them before a job gets a HOME of its own."""
    found = {}
    for var, args in (("UV_CACHE_DIR", ["cache", "dir"]), ("UV_PYTHON_INSTALL_DIR", ["python", "dir"])):
        if os.environ.get(var) or not shutil.which("uv"):
            continue
        r = subprocess.run(["uv", *args], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            found[var] = r.stdout.strip()
    return found


def run_job(job, root, shared, timeout, running, fast):
    module, index, count = job
    d = root / f"{module[5:]}-{index}"
    for sub in ("home", "cache", "tmp", "locks"):
        (d / sub).mkdir(parents=True)
    env = {**os.environ, **shared, "HOME": str(d / "home"), "USERPROFILE": str(d / "home"),
           "TEMPO_CACHE": str(d / "cache"), "TEMPO_LOCK_DIR": str(d / "locks"),
           "TMPDIR": str(d / "tmp"), "TEMP": str(d / "tmp"), "TMP": str(d / "tmp")}
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    started, timed_out = time.monotonic(), False
    with open(d / "log.txt", "wb") as log:  # a file, not a pipe: a process a test leaves behind cannot hold us open
        proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker", module, str(index),
                                 str(count), str(d / "result.json"), *(["fast"] if fast else [])], cwd=str(PLUGIN), env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **group)
        running.add(proc)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
        finally:
            running.discard(proc)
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
    if argv[:1] == ["--worker"]:
        return worker(argv[1], int(argv[2]), int(argv[3]), argv[4], argv[5:] == ["fast"])
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*", help="test files to run (test_state or test_state.py); default: all")
    ap.add_argument("--changed", nargs="?", const="origin/develop", metavar="BASE",
                    help="pick the files from what changed since BASE (default origin/develop)")
    ap.add_argument("-j", "--jobs", type=int, default=max(2, min(8, os.cpu_count() or 2)), help="processes at once")
    ap.add_argument("--timeout", type=int, default=900, help="seconds one job may take")
    ap.add_argument("--list", action="store_true", help="say which files would run, and run nothing")
    a = ap.parse_args(argv)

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
    if a.changed:
        chosen, why = pick(a.changed)
        print(f"run_tests: {why}", flush=True)
        fast = chosen is not None
        names = [s.split(".")[0] for s in chosen] if fast else every
    names = sorted(set(names)) or every
    if a.list:
        print("\n".join(FAST if fast else names))
        return 0

    slices = {} if fast else SLICES
    jobs = [(m, i, slices.get(m, 1)) for m in names for i in range(slices.get(m, 1))]
    order = list(SLICES)
    jobs.sort(key=lambda j: order.index(j[0]) if j[0] in order else len(order))
    root = Path(tempfile.mkdtemp(prefix="tt-")).resolve()
    shared, running, done = uv_dirs(), set(), []
    started = time.monotonic()
    print(f"run_tests: {len(names)} files in {len(jobs)} jobs, {a.jobs} at once", flush=True)
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs)
    try:
        futures = [pool.submit(run_job, j, root, shared, a.timeout, running, fast) for j in jobs]
        for f in concurrent.futures.as_completed(futures):
            r = f.result()
            done.append(r)
            ok = not r["problem"] and not r["result"]["bad"]
            count = r["result"]["run"] if r["result"] else "?"
            print(f"{'ok  ' if ok else 'FAIL'} {label(r['job'])}: {count} tests, {r['seconds']:.1f}s", flush=True)
    except BaseException:
        for f in futures:
            f.cancel()
        for proc in list(running):
            kill_tree(proc)
        raise
    finally:
        pool.shutdown()

    total = failed = 0
    loaded, selected = {}, {}
    for r in sorted(done, key=lambda r: r["job"]):
        module, res = r["job"][0], r["result"]
        if res:
            total += res["run"]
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

    skipped = sum(r["result"]["skipped"] for r in done if r["result"])
    print(f"\nRan {total} tests in {time.monotonic() - started:.1f}s: "
          f"{f'FAILED ({failed} problems)' if failed else 'OK'}, {skipped} skipped")
    if failed:
        print(f"logs: {root}")
    else:
        shutil.rmtree(root, ignore_errors=True)
    sys.stdout.flush()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
