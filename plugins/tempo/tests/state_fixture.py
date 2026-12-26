#!/usr/bin/env python3
"""A scratch store for the live checks of tempo_state.py: nothing outside its folder is read or written.

    state_fixture.py make <F> --old [--home] [--live-session] [--live-supervisor]
                                                   the same repo with three tasks written by TEMPO 0.53.1's own
                                                   scripts (commit 8913df2) and no store: T-001 in BUILD, T-002, and
                                                   T-003 with a state.md only. --live-session: a process that reads as
                                                   a Claude session, listed by a sessions file; it ends by itself. Two fleet records
                                                   as 0.53.1 wrote them, AV-1 (DONE) and AV-2 (WAITING), and a usage
                                                   reading, and a paused campaign camp-1 of three nodes.
                                                   T-002 waits on a question whose Pushover alert was sent, as the
                                                   ledger of 0.53.1 says; <F>/notify.yaml is a stub channel
                                                   --live-supervisor: a process that reads as AV-2's
                                                   `_supervise`, named in its record; it ends by itself
    state_fixture.py make <F> [--home] [--empty]   a git repo <F>/repo with two tasks, and the `export` lines to set.
                                                   --home: <F> is HOME and the store is its ~/.tempo (no TEMPO_CACHE).
                                                   --empty: no task and no store.
                                                   The calling session is registered for the two tasks
    state_fixture.py clones <F> [--tasks]          the same kind of fixture with two clones <F>/a and <F>/b of one
                                                   repo, one with an ssh and one with an https remote; --tasks: a
                                                   T-001 in each

With the exports of one of these set:

    state_fixture.py access <F> read <task folder>          the task's state as JSON
    state_fixture.py access <F> next <task folder> <text>   set its next action, and print the state
    state_fixture.py hold <F> <seconds>                     hold the store's write lock that long
    state_fixture.py newer-schema <F> [--additive]          make the store a newer plugin's: both schema numbers go up;
                                                            --additive: a table is added and `version` alone goes up
    state_fixture.py lose-store <F>                         remove the store (a --home fixture: only there can it be lost)
    state_fixture.py break-store <F> [--row]                overwrite the store with bytes that are no database;
                                                            --row: one event's text is no UTF-8, the rest is sound
    state_fixture.py old-write <F>                          as TEMPO 0.53.1 after an import: claim and init T-009,
                                                            write a state.json into T-001, and list both in a live
                                                            session
    state_fixture.py only-affected <F>                      remove the Python record and print the exports under which
                                                            no fixed Python is found; exit 1 when one still is

`access` exits 0, or 5 with the line of the refusal. The script starts again on a fixed Python when it has to.
"""
import argparse
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_python  # noqa: E402

SETUPS = ("make", "clones")
OLD_PLUGIN = "8913df2"  # the release of TEMPO 0.53.1
SESSION_SECONDS = 600


def environment(root, home_store):
    """The variables of a fixture in `root`, None for one that is to be unset. uv keeps its Pythons and packages
    under the real HOME, so they are named before HOME moves."""
    real = Path.home()
    uv = {name: os.environ.get(name) or str(real.joinpath(*where)) for name, where in (
        ("UV_PYTHON_INSTALL_DIR", (".local", "share", "uv", "python")), ("UV_CACHE_DIR", (".cache", "uv")))}
    home = root if home_store else root / "home"
    return {"HOME": str(home), "USERPROFILE": str(home),
            "TEMPO_CACHE": None if home_store else str(root / "cache"),
            "TEMPO_CHECKOUT_STORE": "1" if home_store else None,
            "TEMPO_LOCK_DIR": str(root / "locks"), "TEMPO_MACHINE_FILE": str(root / "machine" / "machine.json"),
            "TEMPO_NOTIFY": "0", "XDG_CONFIG_HOME": None, **uv}


def apply(variables):
    for name, value in variables.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def show(variables):
    for name, value in variables.items():
        print(f"unset {name}" if value is None else f"export {name}={shlex.quote(value)}")


def inside(root, name):
    value = os.environ.get(name)
    return bool(value) and root in Path(value).resolve().parents


def guard(root):
    """A verb that reads or writes a store runs only under the fixture's own exports."""
    good = inside(root, "TEMPO_MACHINE_FILE") and inside(root, "TEMPO_LOCK_DIR")
    if os.environ.get("TEMPO_CHECKOUT_STORE") == "1" or not os.environ.get("TEMPO_CACHE"):
        good = good and Path.home().resolve() == root
    if not good:
        sys.exit(f"state_fixture: set the exports that `make` or `clones` printed for {root} first")


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=fixture", "-c", "user.email=fixture@example.test",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def repo(folder, remote=None):
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "develop")
    (folder / "README.md").write_text("A scratch repo.\n", encoding="utf-8")
    git(folder, "add", "README.md")
    git(folder, "commit", "-q", "-m", "start")
    if remote:
        git(folder, "remote", "add", "origin", remote)


def make_task(folder, title):
    import tempo_state
    tempo_state.STORE_GROUPS.add("tasks")
    state = tempo_state.new_state(folder.name, "FEATURE", title, "develop", "0000000")
    if tempo_state.create(folder, state, event={"ev": "init"}) is None:
        sys.exit(f"state_fixture: {folder} holds a task already")
    return state


def register_session(folders):
    """The calling session works on these tasks. Without a Claude process or TEMPO_OWNER there is none to register."""
    import tempo_procs
    import tempo_state
    owner = tempo_procs.find_owner()
    for folder in folders if owner else ():
        tempo_state.register(folder, owner)


def cache_folder():
    return Path(os.environ.get("TEMPO_CACHE") or Path.home() / ".cache" / "tempo")


def old_scripts(root):
    """The orchestrator scripts of 0.53.1, taken from this repo's history into <root>/old."""
    target = root / "old"
    scripts = target / "plugins" / "tempo" / "skills" / "orchestrator" / "scripts"
    if not scripts.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        archive = target / "plugin.tar"
        git(Path(__file__).resolve().parents[3], "archive", "-o", str(archive), OLD_PLUGIN, "plugins/tempo")
        with tarfile.open(archive) as tar:
            tar.extractall(target)
        archive.unlink()
    return scripts


def old(root, *args):
    """One command of 0.53.1's tempo_state.py."""
    subprocess.run([sys.executable, str(old_scripts(root) / "tempo_state.py"), *map(str, args)], check=True,
                   capture_output=True, cwd=str(root / "repo"))


def old_init(root, folder, title):
    old(root, "init", folder, "--task", folder.name, "--title", title, "--flow", "FEATURE", "--base-branch", "develop",
        "--base-commit", "0000000")


def drop_sessions():
    """0.53.1 lists the Claude session that runs it: the fixture keeps only the sessions it makes itself."""
    for path in (cache_folder() / "sessions").glob("*.json"):
        path.unlink()


def session_file(pid, folders):
    folder = cache_folder() / "sessions"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{pid}.json").write_text(json.dumps([str(f.resolve()) for f in folders]), encoding="utf-8")


def live_session(root, folders):
    """A process whose command line reads as Claude Code's, and its sessions file."""
    import tempo_os
    fake = root / "fake" / "claude"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f"import time\ntime.sleep({SESSION_SECONDS})\n", encoding="utf-8")
    process = tempo_os.spawn([sys.executable, str(fake)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    session_file(process.pid, folders)
    print(f"# SESSION: pid {process.pid} is listed as a Claude session; end it with `kill {process.pid}`")


def fleet_record(root, key, status, **more):
    """A fleet record in the format of 0.53.1, of a headless worker with no live process."""
    at = time.time() - 3600
    repo_folder = str(root / "repo")
    rec = {"key": key, "repo": repo_folder, "cwd": repo_folder, "request": f"a request of {key}", "flow": "feature",
           "lane": "S", "plan_only": False, "after": [], "stack_on": None, "backend": "headless",
           "backend_why": "fixture", "fleet": {"notify": False, "poll_seconds": 1}, "cap": 3, "required_checks": [],
           "status": status, "reason": None, "created": at, "updated": at, "moves": 2, "session_id": f"sid-{key}",
           "run_id": f"run-{key}", "runs": [{"start": at, "end": at + 600, "turns": 3, "usd": 0.5,
                                             "backend": "headless", "terminal": None}], **more}
    path = cache_folder() / "fleet" / f"{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, indent=1, sort_keys=True), encoding="utf-8")


def live_supervisor(root, key):
    """A process whose command line reads as a fleet supervisor of 0.53.1."""
    import tempo_os
    fake = root / "fake" / "tempo_fleet.py"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f"import time\ntime.sleep({SESSION_SECONDS})\n", encoding="utf-8")
    process = tempo_os.spawn([sys.executable, str(fake), "_supervise", key], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"# SUPERVISOR: pid {process.pid} is the supervisor of {key}; end it with `kill {process.pid}`")
    return process.pid


def old_fleet(a, root):
    pid = live_supervisor(root, "AV-2") if a.live_supervisor else None
    fleet_record(root, "AV-1", "DONE", ended=time.time() - 3000)
    fleet_record(root, "AV-2", "WAITING", reason="a question", supervisor_pid=pid)
    reading = {"used_pct": 12.0, "resets_at": time.time() + 3600, "at": time.time() - 60, "source": "statusline"}
    usage = {"version": 1, "dirs": {os.path.realpath(root / "home" / ".claude"): {"five_hour": reading}}}
    (cache_folder() / "usage.json").write_text(json.dumps(usage), encoding="utf-8")


OLD_CAMPAIGN = """import json, sys
sys.path.insert(0, sys.argv[1])
import tempo_campaign as c
repo, plan_path = sys.argv[2], sys.argv[3]
plan = json.load(open(plan_path))
settings = c.merge_settings({})
rec = c.new_record(plan, plan_path, repo, settings, 3, c.analyze(plan, settings))
rec.update(state="PAUSED", reason="paused by you")
c._save(rec)
"""


def old_campaign(root):
    """A paused campaign of three nodes, its record written by 0.53.1's own script."""
    folder = root / "repo" / ".tempo" / "campaigns" / "camp-1"
    folder.mkdir(parents=True)
    nodes = [{"id": nid, "key": key, "ticket": None, "title": title, "flow": "feature", "lane": "S", "heavy": False,
              "request": title, "decided": [], "questions": []}
             for nid, key, title in (("A", "AV-3", "Show the total"), ("B", "AV-4", "Keep the sort order"),
                                     ("C", "AV-5", "Name the failed file"))]
    plan = {"version": 1, "id": "camp-1", "title": "A batch of three", "repo": str(root / "repo"),
            "source": {"kind": "pasted", "ref": None}, "backend": None, "nodes": nodes,
            "edges": [{"from": "A", "to": "B", "kind": "after-pr", "source": "explicit"}]}
    (folder / "plan.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    subprocess.run([sys.executable, "-c", OLD_CAMPAIGN, str(old_scripts(root)), str(root / "repo"),
                    str(folder / "plan.json")], check=True, cwd=str(root / "repo"))


def old_make(a, root):
    """Three tasks and what lies around them, written by 0.53.1, and no store."""
    tempo = root / "repo" / ".tempo"
    one, two, three = (tempo / f"T-00{n}" for n in (1, 2, 3))
    for folder, title in ((one, "Show the saved total"), (two, "Keep the chosen sort order"),
                          (three, "Say which file failed")):
        old(root, "claim", tempo)
        old_init(root, folder, title)
    old(root, "set", one, "--stage", "BUILD", "--lane", "M", "--next", "build the total")
    old(root, "wo", one, "WO-01", "--status", "BUILDING", "--branch", "tempo/total-wo-01")
    old(root, "set", three, "--stage", "PLAN", "--next", "plan the message")
    (three / "state.json").unlink()  # a task from whose folder only state.md is left
    (one / "procs.json").write_text(json.dumps([{"label": "db", "pid": 0, "stop": "true"}]), encoding="utf-8")
    for name in ("task.md", "spec.md"):
        (one / name).write_text(f"# {name}\n", encoding="utf-8")
    cache = cache_folder()
    for path, text in (("notify/runner.json", "{}\n"), ("logs/fleet.log", "a log line\n"),
                       ("reports/T-001.md", "# Report\n")):
        (cache / path).parent.mkdir(parents=True, exist_ok=True)
        (cache / path).write_text(text, encoding="utf-8")
    old_wait(root, two)
    drop_sessions()
    old_fleet(a, root)
    old_campaign(root)
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    session_file(ended.pid, [one])
    if a.live_session:
        live_session(root, [one, two])


def old_write(root):
    tempo = root / "repo" / ".tempo"
    old(root, "claim", tempo, "--id", "T-009")
    old_init(root, tempo / "T-009", "Sort by date too")
    old_init(root, tempo / "T-001", "Written by the older plugin")
    drop_sessions()
    live_session(root, [tempo / "T-001", tempo / "T-009"])
    return 0


def old_wait(root, folder):
    """T-002 waits on a question, and the notifier of 0.53.1 sent its alert: its ledger, in that format. The notify
    file sets a Pushover channel with made-up keys, which TEMPO_PUSHOVER_API points at the stand-in, and no banner."""
    (folder / "esc-1.md").write_text("## 1 Question\nWhich order comes first?\n", encoding="utf-8")
    old(root, "wait", folder, "esc-1.md")
    state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    sent = {"state": "sent", "at": time.time(), "attempts": 1, "reason": ""}
    ledger = {"seq": state["wait_seq"], "task": folder.name, "dir": str(folder.resolve()), "steps": {"alert": {"pushover": sent}},
              "dismissed": False, "receipt": None, "cancels": [], "logged": False,
              "owner": {"task": state["task"], "started": state["started"]}}
    tag = hashlib.sha1(str(folder.resolve()).encode()).hexdigest()[:12]
    path = cache_folder() / "notify" / "waits" / f"{tag}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=1) + "\n", encoding="utf-8")
    (root / "notify.yaml").write_text("pushover:\n  user_key: uQA\n  app_token: aQA\ndesktop:\n  enabled: false\n",
                                      encoding="utf-8")
    (root / "notify.yaml").chmod(0o600)
    print(f"# STUB CHANNEL: python3 {Path(__file__).with_name('notify_standin.py')} --port <n> --log {root}/requests.jsonl; "
          f"then export TEMPO_NOTIFY_FILE={root}/notify.yaml TEMPO_PUSHOVER_API=http://127.0.0.1:<n>, "
          "and unset TEMPO_NOTIFY")


def setup(a, root):
    if a.verb == "clones":
        for name, url in (("a", "git@example.test:acme/widgets.git"), ("b", "https://example.test/acme/widgets")):
            repo(root / name, url)
            if a.tasks:
                make_task(root / name / ".tempo" / "T-001", f"A task of clone {name}")
    else:
        root.mkdir(parents=True, exist_ok=True)
        if a.old:
            repo(root / "repo")
            old_make(a, root)
        elif not a.empty:
            repo(root / "repo")
            tasks = [(root / "repo" / ".tempo" / "T-001", "Show the saved total"),
                     (root / "repo" / ".tempo" / "T-002", "Keep the chosen sort order")]
            for folder, title in tasks:
                make_task(folder, title)
            register_session([folder for folder, _ in tasks])
    if not getattr(a, "old", False) and not getattr(a, "empty", False):
        import tempo_state
        tempo_state.start_import()  # as the first command of a machine that has nothing to import
    # opening the store recorded the running Python: a fixture starts without that record
    tempo_python.record_file().unlink(missing_ok=True)


def access(a):
    import tempo_state
    tempo_state.STORE_GROUPS.add("tasks")
    try:
        if a.action == "read":
            state = tempo_state.read(a.folder)
        else:
            if a.text is None:
                sys.exit("state_fixture: `next` takes the text of the next action")
            state = tempo_state.change(a.folder, lambda st: st.update(next=a.text),
                                       event={"ev": "set", "next": a.text})
    except tempo_state.StoreError as e:
        print(e, file=sys.stderr)
        return 5
    print(json.dumps(state, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


def hold(seconds):
    import tempo_db
    with tempo_db.open_backend(tempo_db.location()).write():
        print(f"HOLDING: the write lock for {seconds:g} s", flush=True)
        time.sleep(seconds)
    return 0


def newer_schema(additive):
    import tempo_db
    path = tempo_db.location()["location"]
    if not os.path.isfile(path):
        sys.exit(f"state_fixture: there is no store at {path}")
    con = sqlite3.connect(path, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")
        if additive:
            con.execute("CREATE TABLE a_later_table (uid TEXT PRIMARY KEY, note TEXT)")
            con.execute("UPDATE schema_info SET version = version + 1")
        else:
            con.execute("UPDATE schema_info SET version = version + 1, min_plugin = version + 1")
        con.execute("COMMIT")
        numbers = con.execute("SELECT version, min_plugin FROM schema_info").fetchone()
    finally:
        con.close()
    print(f"NEWER: {path}: version {numbers[0]}, min_plugin {numbers[1]}")
    return 0


def store_file():
    import tempo_db
    path = Path(tempo_db.location()["location"])
    if not path.is_file():
        sys.exit(f"state_fixture: there is no store at {path}")
    return path


def lose_store():
    if os.environ.get("TEMPO_CACHE"):
        sys.exit("state_fixture: a store under TEMPO_CACHE is never lost: make the fixture with --home")
    path = store_file()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    print(f"LOST: {path}")
    return 0


def break_store(row):
    path = store_file()
    if row:
        con = sqlite3.connect(path, isolation_level=None)
        try:
            changed = con.execute("UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE rowid = "
                                  "(SELECT min(rowid) FROM events)").rowcount
        finally:
            con.close()
        if not changed:
            sys.exit(f"state_fixture: {path} holds no event")
        print(f"BROKEN: {path}: one event")
        return 0
    for suffix in ("-wal", "-shm"):  # they could bring the pages back
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    path.write_bytes(b"not a database\n" * 300)
    print(f"BROKEN: {path}")
    return 0


def only_affected(root):
    """No variable moves the fixed places that are searched, so this looks: with the record gone and nothing on PATH
    or among uv's Pythons, a fixed Python that is still found lies in one of them."""
    (root / "bin").mkdir(exist_ok=True)
    changed = {"PATH": os.pathsep.join([str(root / "bin"), "/usr/bin", "/bin"]),
               "UV_PYTHON_INSTALL_DIR": str(root / "no-uv-pythons")}
    apply(changed)
    tempo_python.record_file().unlink(missing_ok=True)
    found = tempo_python.find()
    if found:
        print(f"state_fixture: a fixed Python is still found: {found['path']}", file=sys.stderr)
        return 1
    show(changed)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="state_fixture.py", description="A scratch store for live checks")
    sp = p.add_subparsers(dest="verb", required=True)
    verbs = {name: sp.add_parser(name) for name in (*SETUPS, "access", "hold", "newer-schema", "lose-store",
                                                "break-store", "old-write", "only-affected")}
    for parser in verbs.values():
        parser.add_argument("root")
    verbs["break-store"].add_argument("--row", action="store_true")
    verbs["make"].add_argument("--home", action="store_true")
    verbs["make"].add_argument("--empty", action="store_true")
    verbs["make"].add_argument("--old", action="store_true")
    verbs["make"].add_argument("--live-session", action="store_true")
    verbs["make"].add_argument("--live-supervisor", action="store_true")
    verbs["clones"].add_argument("--tasks", action="store_true")
    verbs["access"].add_argument("action", choices=["read", "next"])
    verbs["access"].add_argument("folder")
    verbs["access"].add_argument("text", nargs="?")
    verbs["hold"].add_argument("seconds", type=float)
    verbs["newer-schema"].add_argument("--additive", action="store_true")
    a = p.parse_args(argv)
    root = Path(a.root).resolve()
    holder = next((p for p in root.parents if (p / ".tempo").is_dir()), None)
    if holder:  # an import without TEMPO_CACHE climbs to that folder and deletes the old files it finds there
        sys.exit(f"state_fixture: {root} lies below {holder}, which holds a .tempo folder: give a folder outside it")
    if a.verb in SETUPS:
        # the second start on a fixed Python finds the record its search wrote here
        if tempo_python.MARK not in os.environ and root.exists() and any(root.iterdir()):
            sys.exit(f"state_fixture: {root} is not empty: give a new folder")
        variables = environment(root, getattr(a, "home", False))
        apply(variables)
    else:
        guard(root)
    tempo_python.switch()  # after the variables: the search then writes its record into the fixture
    root.mkdir(parents=True, exist_ok=True)
    os.chdir(root)  # without TEMPO_CACHE the store looks for old files from the working folder up: stay in here
    if a.verb in SETUPS:
        if shutil.which("git") is None:
            sys.exit("state_fixture: git is not on PATH")
        setup(a, root)
        show(variables)
        return 0
    if a.verb == "old-write":
        return old_write(root)
    if a.verb == "access":
        return access(a)
    if a.verb == "hold":
        return hold(a.seconds)
    if a.verb == "newer-schema":
        return newer_schema(a.additive)
    if a.verb == "lose-store":
        return lose_store()
    if a.verb == "break-store":
        return break_store(a.row)
    return only_affected(root)


if __name__ == "__main__":
    sys.exit(main())
