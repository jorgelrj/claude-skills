"""Which Python may open the store, and how a script on another one starts again on a fixed one. Standard library only;
it imports no other TEMPO module.

A fixed Python is a Python 3.9 or later whose SQLite does not have the WAL-reset bug. The Python record, python.json
beside the machine file, names the one this machine uses.
"""
import glob
import json
import os
import subprocess
import sys
import time
from pathlib import Path

MARK = "TEMPO_PYTHON_SWITCH"  # "<starts so far>:<the path last started>", removed as soon as it is read
FIRST = "TEMPO_PYTHON_FIRST"  # the interpreter the script was first started with, removed as soon as it is read
first = None  # that interpreter, once the script has started again on another
NAMES = ("python3", "python", *(f"python3.{n}" for n in range(9, 20)))
# the folders, or patterns of folders, that are searched after PATH and uv's Pythons
FIXED_PLACES = ("/opt/homebrew/bin", "/usr/local/bin", "/Library/Frameworks/Python.framework/Versions/*/bin")
PROBE_S = 5.0  # for one interpreter's answer
HOOK_S = 2.5  # for a hook that runs again, its probe included
UV_PAGE = "https://docs.astral.sh/uv/getting-started/installation/"
_QUESTION = """import json, os, sqlite3, sys
exe = sys.executable
if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
    exe = os.path.realpath(getattr(sys, "_base_executable", None) or exe)
print(json.dumps({"version": list(sys.version_info[:3]), "sqlite": list(sqlite3.sqlite_version_info), "exe": exe}))
"""


class _OnUse:
    """sqlite3, imported the first time something of it is asked for: a Python built without it runs everything that
    opens no store, and only there does the missing module raise."""

    def __getattr__(self, name):
        import sqlite3
        return getattr(sqlite3, name)


sqlite3 = _OnUse()


def _sqlite_version():
    """The version tuple of this Python's SQLite, None when it was built without sqlite3."""
    try:
        return sqlite3.sqlite_version_info
    except ImportError:
        return None


def affected(version):
    """Whether the SQLite of this version tuple has the WAL-reset bug (https://www.sqlite.org/wal.html section 11).

    3.51.3 and later have the fix, and so do the backports from 3.50.7 and 3.44.6. A version before 3.7.0 has no WAL
    mode and counts as affected."""
    return not (version >= (3, 51, 3) or (3, 50, 7) <= version < (3, 51) or (3, 44, 6) <= version < (3, 45))


def _fixed_here():
    version = _sqlite_version()
    return sys.version_info >= (3, 9) and version is not None and not affected(version)


def fixed():
    """Whether this Python may open the store."""
    return _fixed_here()


def helps():
    """Whether the command line only asks what a script takes, which needs no store. Words after `--` are a command's."""
    words = sys.argv[1:]
    return bool({"-h", "--help"} & set(words[:words.index("--")] if "--" in words else words))


def checkout(leases=False):
    """The folder of a plugin checkout that may not use this machine's store, else None: the folder two levels above
    the plugin root, when it holds a `.git`. TEMPO_CHECKOUT_STORE=1 lifts it, and so does TEMPO_CACHE, except for the
    run leases (`leases`), which are machine-wide also under a cache."""
    if os.environ.get("TEMPO_CHECKOUT_STORE") == "1" or (os.environ.get("TEMPO_CACHE") and not leases):
        return None
    try:
        root = Path(__file__).resolve().parents[5]
    except IndexError:
        return None
    return root if os.path.lexists(root / ".git") else None


# ---------- the record ----------

def record_file():
    """python.json, beside tempo_procs.machine_file()."""
    given = os.environ.get("TEMPO_MACHINE_FILE")
    if given:
        return Path(given).expanduser().with_name("python.json")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "tempo" / "python.json"


def record():
    """The Python record as {"path", "sqlite"}, or None when there is none that can be read."""
    try:
        data = json.loads(record_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("path"), str) else None


def _write_record(found):
    """Write the record by rename. A refused checkout writes none, and a record that cannot be written is no fault."""
    if checkout() is not None:
        return
    try:
        target = record_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        part.write_text(json.dumps(found) + "\n", encoding="utf-8")
        os.replace(part, target)
    except OSError:
        pass


def note_running():
    """Record the running fixed Python when the record is missing or its file is gone. A virtual environment is
    recorded as its base interpreter."""
    if not _fixed_here():
        return
    known = record()
    if known and os.path.isfile(known["path"]):
        return
    exe = sys.executable
    if sys.prefix != sys.base_prefix:
        exe = os.path.realpath(getattr(sys, "_base_executable", None) or exe)
    _write_record({"path": exe, "sqlite": sqlite3.sqlite_version})


# ---------- finding ----------

def _skips_nothing(folder):
    """Whether the working folder or repo `folder` supplies no Python a person did not install: the home folder, also
    one that is a repo, and a folder without `.git` that holds it or is the root of a drive."""
    home = os.path.expanduser("~")
    home = os.path.normcase(os.path.realpath(home)) if os.path.isabs(home) else None
    this = os.path.normcase(folder)
    if this == home:
        return True
    if os.path.exists(os.path.join(folder, ".git")):
        return False
    return os.path.dirname(folder) == folder or bool(home) and home.startswith(os.path.join(this, ""))


def _inside_repo(path):
    """Whether `path`, or what it links to, lies in the working folder or in its repo."""
    here = os.path.realpath(os.getcwd())
    roots = [here]
    for folder in (Path(here), *Path(here).parents):
        if (folder / ".git").exists():
            roots.append(str(folder))
            break
    roots = [r for r in roots if not _skips_nothing(r)]
    for p in (os.path.realpath(path), os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))):
        p = os.path.normcase(p)
        if any(p == r or p.startswith(os.path.join(r, "")) for r in map(os.path.normcase, roots)):
            return True
    return False


def _in_folder(folder, names):
    for name in names:
        path = os.path.join(folder, name + (".exe" if os.name == "nt" else ""))
        if os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK)):
            yield path


def _path_folders():
    return [f for f in (e.strip('"') for e in os.environ.get("PATH", "").split(os.pathsep)) if f and os.path.isabs(f)]


def _on_path(name):
    """`name` in an absolute folder of PATH that no repo supplies, else None."""
    for folder in _path_folders():
        for path in _in_folder(folder, (name,)):
            if not _inside_repo(path):
                return path
    return None


def _uv_pythons():
    root = os.environ.get("UV_PYTHON_INSTALL_DIR")
    if not root:
        root = os.path.join(os.environ.get("APPDATA", ""), "uv", "python") if os.name == "nt" \
            else os.path.expanduser("~/.local/share/uv/python")
    rest = ("*", "python.exe") if os.name == "nt" else ("*", "bin", "python3")
    return sorted(glob.glob(os.path.join(glob.escape(root), *rest)))


def _searched():
    """The interpreters of the places that are searched, in their order."""
    for folder in _path_folders():
        yield from _in_folder(folder, NAMES)
    yield from _uv_pythons()
    for pattern in FIXED_PLACES:
        for folder in sorted(glob.glob(pattern)):
            yield from _in_folder(folder, NAMES)


def _ask(path, timeout):
    """What an interpreter says about itself: {"version", "sqlite", "exe"}, or None."""
    try:
        r = subprocess.run([path, "-I", "-c", _QUESTION], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        if r.returncode or not isinstance(got["exe"], str):
            return None
        return {"version": tuple(map(int, got["version"])), "sqlite": tuple(map(int, got["sqlite"])),
                "exe": got["exe"]}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        return None


def _is_fixed(answer):
    return bool(answer) and answer["version"] >= (3, 9) and not affected(answer["sqlite"])


def find(limit=10.0, skip=None):
    """A fixed Python as {"path", "sqlite"}, or None: the recorded one first, then the places searched, for `limit`
    seconds at most. `skip` is a path or a list of paths that are not to be taken."""
    end = time.monotonic() + limit
    avoid = {os.path.realpath(p) for p in ([skip] if isinstance(skip, str) else skip or ()) if p}
    known = record()

    def candidates():
        if known and os.path.isfile(known["path"]):
            yield known["path"]
        for path in _searched():
            if not _inside_repo(path):
                yield path

    seen = set()
    for path in candidates():
        if path in seen or os.path.realpath(path) in avoid:
            continue
        seen.add(path)
        left = end - time.monotonic()
        if left <= 0:
            break
        got = _ask(path, min(left, PROBE_S))
        if _is_fixed(got) and os.path.realpath(got["exe"]) not in avoid:
            return {"path": got["exe"], "sqlite": ".".join(map(str, got["sqlite"]))}
    return None


# ---------- the refusal ----------

def _has_affected(paths, minor=None):
    for path in paths:
        got = _ask(path, PROBE_S)
        if got and affected(got["sqlite"]) and (minor is None or got["version"][:2] == minor):
            return True
    return False


def _advice():
    """The one command that gets a fixed Python here. TEMPO never runs it."""
    if _on_path("uv"):
        how = "upgrade" if _has_affected(_uv_pythons(), (3, 12)) else "install"
        return f"run `uv python {how} 3.12`"
    brew = _on_path("brew")
    if brew:
        theirs = _has_affected(_in_folder(os.path.dirname(brew), NAMES))
        return f"run `{'brew upgrade python sqlite' if theirs else 'brew install python'}`"
    return f"install uv ({UV_PAGE}), then run `uv python install 3.12`"


def refusal():
    """The one line of a command that found no fixed Python."""
    has = "no sqlite3 module" if _sqlite_version() is None else f"SQLite {sqlite3.sqlite_version}"
    return (f"REFUSED: {sys.executable} has {has} and no fixed Python was found: TEMPO needs "
            "Python 3.9 or later with SQLite 3.51.3 or later, 3.50.7 or later 3.50.x, or 3.44.6 or later 3.44.x: "
            f"{_advice()}")


# ---------- starting again ----------

def _start(target, mark):
    """Run this script again on `target`, with the same arguments, folder, stdin and output. Outside Windows the process
    stays the same one. Returns only when `target` cannot be started."""
    rest = sys.orig_argv[1:] if hasattr(sys, "orig_argv") \
        else [*subprocess._args_from_interpreter_flags(), *sys.argv]
    os.environ[MARK] = mark
    os.environ[FIRST] = first or sys.executable
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        if os.name == "nt":
            sys.exit(subprocess.call([target, *rest]))
        os.execv(target, [target, *rest])
    except OSError:
        del os.environ[MARK], os.environ[FIRST]


def switch(search=True, required=True):
    """True on a fixed Python. Else start again on one, which never returns: the recorded one first, else one that is
    searched for (unless `search` is False) and then recorded. A recorded one that turns out affected is searched past
    once, and no run starts itself more than twice. With none, print the refusal and exit 5, or return False when
    `required` is False. Call it before reading stdin or changing anything."""
    global first
    starts, _, tried = os.environ.pop(MARK, "").partition(":")
    first = os.environ.pop(FIRST, None)
    os.environ.pop("__PYVENV_LAUNCHER__", None)
    if _fixed_here():
        return True
    starts = int(starts) if starts.isdigit() else 0
    if starts < 2:
        if not starts:
            known = record()
            if known and os.path.isfile(known["path"]) and known["path"] != sys.executable:
                _start(known["path"], f"1:{known['path']}")
                tried = known["path"]
        if search:
            found = find(skip=[sys.executable, tried])
            if found:
                _write_record(found)
                _start(found["path"], f"{starts + 1}:{found['path']}")
    if required:
        print(refusal(), file=sys.stderr)
        sys.exit(5)
    return False


_no_rerun = set()  # the runs again that failed in this process: a second check of one hook does not pay for one twice


def rerun_hook(raw, limit=None):
    """Run this hook's own file again on the recorded Python, with `raw` as its stdin, and print what it printed.
    Returns its exit code, or None when no recorded Python works: also when the run failed and printed nothing, so that
    the caller goes on by itself. It never searches and takes `limit` seconds at most (HOOK_S by default). The run is
    told in TEMPO_HOOK_END by when it has to have printed."""
    known = record()
    if os.environ.get(MARK) or not known or not os.path.isfile(known["path"]):
        return None
    limit = limit or HOOK_S
    tried = (known["path"], os.path.abspath(sys.argv[0]), raw)
    if tried in _no_rerun:
        return None
    end = time.monotonic() + limit
    if not _is_fixed(_ask(known["path"], min(limit, PROBE_S))):
        _no_rerun.add(tried)
        return None
    env = {**os.environ, MARK: "2:"}
    env.pop("__PYVENV_LAUNCHER__", None)
    env["TEMPO_HOOK_END"] = str(time.time() + end - time.monotonic() - 1.0)  # 1 s to print and exit
    try:
        r = subprocess.run([known["path"], os.path.abspath(sys.argv[0]), *sys.argv[1:]], input=raw, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=env,
                           timeout=max(end - time.monotonic(), 0.1))
    except (OSError, subprocess.SubprocessError):
        _no_rerun.add(tried)
        return None
    sys.stderr.write(r.stderr)
    if r.returncode and not r.stdout:  # died with no answer
        _no_rerun.add(tried)
        return None
    sys.stdout.write(r.stdout)
    return r.returncode
