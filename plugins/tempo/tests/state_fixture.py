#!/usr/bin/env python3
"""A scratch store for the live checks of tempo_state.py: nothing outside its folder is read or written.

    state_fixture.py make <F> [--home] [--empty]   a git repo <F>/repo with two tasks, and the `export` lines to set.
                                                   --home: <F> is HOME and the store is its ~/.tempo (no TEMPO_CACHE).
                                                   --empty: no task and no store.
                                                   The two tasks and the calling session are also written as old files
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
    state_fixture.py break-store <F>                        overwrite the store with bytes that are no database
    state_fixture.py only-affected <F>                      remove the Python record and print the exports under which
                                                            no fixed Python is found; exit 1 when one still is

`access` exits 0, or 5 with the line of the refusal. The script starts again on a fixed Python when it has to.
"""
import argparse
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_python  # noqa: E402

SETUPS = ("make", "clones")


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


def old_files(tasks):
    """The same tasks and one session, the calling one, as old files: what normal commands read until their group
    moves to the store. Without a Claude process or TEMPO_OWNER there is no session to register."""
    import state_seed
    import tempo_procs
    import tempo_state
    tempo_state.STORE_GROUPS.discard("tasks")
    for folder, state in tasks:
        state_seed.seed_task(folder.parent, folder.name, state, events=[{"ev": "init"}])
        tempo_state.register(folder, 0)  # the registry: what lists a task without --root
    owner = tempo_procs.find_owner()
    if owner:
        state_seed.seed_session(owner, [folder.resolve() for folder, _ in tasks])


def setup(a, root):
    if a.verb == "clones":
        for name, url in (("a", "git@example.test:acme/widgets.git"), ("b", "https://example.test/acme/widgets")):
            repo(root / name, url)
            if a.tasks:
                make_task(root / name / ".tempo" / "T-001", f"A task of clone {name}")
    else:
        root.mkdir(parents=True, exist_ok=True)
        if not a.empty:
            repo(root / "repo")
            old_files([(folder, make_task(folder, title)) for folder, title in (
                (root / "repo" / ".tempo" / "T-001", "Show the saved total"),
                (root / "repo" / ".tempo" / "T-002", "Keep the chosen sort order"))])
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


def break_store():
    path = store_file()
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
                                                "break-store", "only-affected")}
    for parser in verbs.values():
        parser.add_argument("root")
    verbs["make"].add_argument("--home", action="store_true")
    verbs["make"].add_argument("--empty", action="store_true")
    verbs["clones"].add_argument("--tasks", action="store_true")
    verbs["access"].add_argument("action", choices=["read", "next"])
    verbs["access"].add_argument("folder")
    verbs["access"].add_argument("text", nargs="?")
    verbs["hold"].add_argument("seconds", type=float)
    verbs["newer-schema"].add_argument("--additive", action="store_true")
    a = p.parse_args(argv)
    root = Path(a.root).resolve()
    if a.verb in SETUPS:
        # the second start on a fixed Python finds the record its search wrote here
        if tempo_python.MARK not in os.environ and root.exists() and any(root.iterdir()):
            sys.exit(f"state_fixture: {root} is not empty: give a new folder")
        variables = environment(root, getattr(a, "home", False))
        apply(variables)
    else:
        guard(root)
    tempo_python.switch()  # after the variables: the search then writes its record into the fixture
    if a.verb in SETUPS:
        if shutil.which("git") is None:
            sys.exit("state_fixture: git is not on PATH")
        setup(a, root)
        show(variables)
        return 0
    if a.verb == "access":
        return access(a)
    if a.verb == "hold":
        return hold(a.seconds)
    if a.verb == "newer-schema":
        return newer_schema(a.additive)
    if a.verb == "lose-store":
        return lose_store()
    if a.verb == "break-store":
        return break_store()
    return only_affected(root)


if __name__ == "__main__":
    sys.exit(main())
