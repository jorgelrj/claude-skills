"""Source scans that guard the store.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_db  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import register  # noqa: E402

# A string that reads as a statement, wherever it stands. In a file that imports tempo_db every string counts, so a
# clause that is joined to a statement is read too.
STATEMENT = re.compile(r"^\s*(SELECT\s.+?\sFROM\b|SELECT\s+[\w*]+\s*\(|INSERT\s+(OR\s+\w+\s+)?INTO\b|UPDATE\s+\w+\s+SET\b|"
                       r"DELETE\s+FROM\b|CREATE\s+(UNIQUE\s+)?(TABLE|INDEX|TRIGGER)\b|ALTER\s+TABLE\b|"
                       r"DROP\s+(TABLE|INDEX)\b|PRAGMA\s|REPLACE\s+INTO\b|WITH\s+\w+\s+AS\b)", re.I | re.S)
NOT_PORTABLE = re.compile(r"\bPRAGMA\b|\browid\b|\bAUTOINCREMENT\b|\bINSERT\s+OR\b|\bjson_extract\b|\bdatetime\s*\(", re.I)


def strings(source):
    """(line, text) of every string outside class SqliteBackend and docstrings. An f-string is one text."""
    def walk(node):
        if isinstance(node, ast.ClassDef) and node.name == "SqliteBackend":
            return
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # a docstring
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr):
            yield node.lineno, "".join(v.value if isinstance(v, ast.Constant) else "?" for v in node.values)
        else:
            for child in ast.iter_child_nodes(node):
                yield from walk(child)

    return walk(ast.parse(source))


def uses_the_store(source):
    for node in ast.walk(ast.parse(source)):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module] if isinstance(node, ast.ImportFrom) else []
        if "tempo_db" in names:
            return True
    return False


def not_portable(source, name=""):
    every = name == "tempo_db.py" or uses_the_store(source)
    return [(line, text) for line, text in strings(source)
            if (every or STATEMENT.match(text)) and NOT_PORTABLE.search(text)]


def imports_at_load(source, module):
    """The lines that import `module` when the file is imported: outside every function."""
    def walk(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        if any(n == module or n.startswith(module + ".") for n in names):
            yield node.lineno
        for child in ast.iter_child_nodes(node):
            yield from walk(child)

    return list(walk(ast.parse(source)))


SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
ENTRIES = sorted([*PLUGIN.glob("skills/*/scripts/*.py"), *PLUGIN.glob("hooks/*.py")])
# a Python built without the module; TEMPO_TEST_SQLITE gives it back to the Python that a command switches to
WITHOUT = """import os, sys
if not os.environ.get("TEMPO_TEST_SQLITE"):
    sys.modules["sqlite3"] = None
"""
IMPORT_ALL = """import importlib.util, sys
import sitecustomize
assert sys.modules.get("sqlite3", 1) is None
failed = []
for number, path in enumerate(sys.argv[1:]):
    try:
        spec = importlib.util.spec_from_file_location(f"entry{number}", path)
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    except Exception as e:
        failed.append(f"{path}: {type(e).__name__}: {e}")
print("\\n".join(failed))
"""


class WithoutSqlite(unittest.TestCase):
    """A Python built without sqlite3 runs everything that opens no store as before."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-nosqlite-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        blocked = self.tmp / "blocked"
        blocked.mkdir()
        (blocked / "sitecustomize.py").write_text(WITHOUT, encoding="utf-8")
        self.env = {**os.environ, "HOME": str(self.tmp / "home"), "USERPROFILE": str(self.tmp / "home"),
                    "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_LOCK_DIR": str(self.tmp / "locks"),
                    "TEMPO_MACHINE_FILE": str(self.tmp / "machine" / "machine.json"), "TEMPO_NOTIFY": "0",
                    "TEMPO_OWNER": "4242", "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("TEMPO_TEST_SQLITE", "TEMPO_PYTHON_SWITCH", "PYTHONPATH"):
            self.env.pop(name, None)
        self.without = {**self.env, "PYTHONPATH": str(blocked)}

    def run_python(self, env, *args, stdin="", cwd=None):
        return subprocess.run([sys.executable, *map(str, args)], input=stdin, capture_output=True, text=True,
                              env=env, cwd=str(cwd or self.tmp), timeout=120)

    def test_no_file_imports_sqlite3_at_load(self):
        files = [p for folder in ("skills", "hooks") for p in sorted((PLUGIN / folder).rglob("*.py"))]
        self.assertIn(SCRIPTS / "tempo_db.py", files)
        self.assertEqual({p.name: lines for p in files
                          if (lines := imports_at_load(p.read_text(encoding="utf-8"), "sqlite3"))}, {})
        self.assertEqual(imports_at_load("class A:\n    import sqlite3\ndef f():\n    import sqlite3\n", "sqlite3"),
                         [2])

    def test_every_script_and_hook_is_imported(self):
        got = self.run_python(self.without, "-c", IMPORT_ALL, *ENTRIES)
        self.assertEqual((got.returncode, got.stdout.strip()), (0, ""), got.stderr)

    def test_every_script_is_started(self):
        for script in ENTRIES:
            if script.parent.name == "hooks":
                continue
            with self.subTest(script.name):
                got = self.run_python(self.without, script, "--help")
                self.assertNotIn("sqlite3", got.stderr)
                self.assertNotIn("Traceback", got.stderr)

    def test_show_list_and_the_hooks_answer_as_with_it(self):
        repo = self.tmp / "repo"
        task = repo / ".tempo" / "T-001"
        for args in (["init", "-q", "-b", "feat/x"],
                     ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"]):
            subprocess.run(["git", *args], cwd=repo if repo.is_dir() else repo.mkdir() or repo, check=True)
        made = self.run_python(self.env, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import tempo_state; "
                               "tempo_state.create(sys.argv[2], tempo_state.new_state('T-001', 'FEATURE', 'A title', "
                               "'develop', 'abc1234'))", SCRIPTS, task)
        self.assertEqual(made.returncode, 0, made.stderr)
        register(self.tmp / "cache", [task], self.env)

        def hook(name, tool, value, agent=None):
            payload = {"tool_name": tool, "tool_input": value, "cwd": str(repo), "hook_event_name": "PreToolUse",
                       "session_id": "s", **({"agent_type": agent} if agent else {})}
            return (PLUGIN / "hooks" / name,), json.dumps(payload)

        for args in ((SCRIPTS / "tempo_state.py", "show", task), (SCRIPTS / "tempo_dash.py", "list")):
            with self.subTest(args[0].name):  # they read the store, so they say in one line that they cannot
                got = self.run_python(self.without, *args, cwd=repo)
                self.assertEqual(got.returncode, 5, got.stdout + got.stderr)
                [line] = (got.stdout + got.stderr).strip().splitlines()
                self.assertIn("REFUSED: ", line)
                self.assertIn("has no sqlite3 module", line)
        calls = {
            "guard_write": hook("guard_write.py", "Write", {"file_path": str(repo / "src" / "a.py"), "content": "x"},
                                "tempo:reviewer"),
            "guard_bash push": hook("guard_bash.py", "Bash", {"command": "git push origin develop"}),
            "guard_bash spawn": hook("guard_bash.py", "Bash", {"command": "nohup sleep 100 > out.log 2>&1 &"}),
            "reorient": ((PLUGIN / "hooks" / "reorient.py",), json.dumps({"source": "compact", "cwd": str(repo)})),
        }
        for name, (args, stdin) in calls.items():
            with self.subTest(name):
                got = self.run_python(self.without, *args, stdin=stdin, cwd=repo)
                self.assertEqual(got.returncode, 0, got.stdout + got.stderr)  # the call is allowed
                self.assertNotIn("Traceback", got.stderr)
                self.assertNotIn('"deny"', got.stdout)
                if name == "reorient":  # no guard: it has nothing to allow, and adds no note
                    self.assertEqual(got.stdout, "")
                else:
                    said = json.loads(got.stdout)["systemMessage"]
                    self.assertIn("guard is off", said)
                    self.assertIn("tempo_state.py db status", said)

    @unittest.skipIf(os.name == "nt", "needs a shell script as the other Python")
    def test_db_status_switches_or_refuses_with_one_line(self):
        status = (SCRIPTS / "tempo_state.py", "db", "status")
        refused = self.run_python(self.without, *status)
        self.assertEqual(refused.returncode, 5, refused.stderr)
        [line] = (refused.stdout + refused.stderr).strip().splitlines()
        self.assertIn("REFUSED: ", line)
        self.assertIn("has no sqlite3 module", line)
        other = self.tmp / "python3"
        other.write_text(f'#!/bin/sh\nTEMPO_TEST_SQLITE=1 exec "{sys.executable}" "$@"\n', encoding="utf-8")
        other.chmod(0o700)
        (self.tmp / "machine").mkdir(exist_ok=True)
        (self.tmp / "machine" / "python.json").write_text(json.dumps({"path": str(other), "sqlite": "x"}),
                                                          encoding="utf-8")
        switched = self.run_python(self.without, *status)
        self.assertEqual(switched.returncode, 0, switched.stdout + switched.stderr)
        self.assertIn("tempo.db", switched.stdout)


# No switch() for this one: tempo_config.py never opens the store, and it may run in an environment uv made, which
# another Python would not have.
NO_SWITCH = {"tempo_config.py"}
STORE_MODULES = {"tempo_state", "tempo_db"}


def imported(source):
    """The TEMPO modules a file imports, at any depth."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module] if isinstance(node, ast.ImportFrom) else []
        found.update(n for n in names if n and n.startswith("tempo_"))
    return found


def reaches_the_store(path, modules):
    seen, todo = set(), imported(path.read_text(encoding="utf-8"))
    while todo:
        name = todo.pop()
        if name not in seen and name in modules:
            seen.add(name)
            todo |= imported(modules[name].read_text(encoding="utf-8"))
    return bool((seen | {path.stem}) & STORE_MODULES)


def is_main_block(node):
    return isinstance(node, ast.If) and "__name__ == '__main__'" in ast.unparse(node.test)


def calls(node, name):
    return any(isinstance(n, ast.Call) and ast.unparse(n.func) == name for n in ast.walk(node))


def switches_first(source):
    """Whether a `__main__` block that stands before the first other TEMPO import calls tempo_python.switch()."""
    for node in ast.parse(source).body:
        if is_main_block(node) and calls(node, "tempo_python.switch"):
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)) and imported(ast.unparse(node)) - {"tempo_python"}:
            return False
    return False


class EveryEntrySwitches(unittest.TestCase):
    """Every script and hook that can reach the store starts on a fixed Python. Found by their imports."""

    def modules(self):
        return {p.stem: p for p in SCRIPTS.glob("tempo_*.py")}

    def test_every_script_that_reaches_the_store_switches_first(self):
        modules = self.modules()
        reaching = [p for p in ENTRIES if p.parent.name != "hooks" and reaches_the_store(p, modules)
                    and any(is_main_block(n) for n in ast.parse(p.read_text(encoding="utf-8")).body)]
        names = {p.name for p in reaching}
        self.assertLessEqual({"tempo_state.py", "tempo_procs.py", "tempo_run.py", "tempo_distill.py",
                              "tempo_notify_install.py", "tempo_stale.py"}, names)
        self.assertEqual(sorted(p.name for p in reaching if p.name not in NO_SWITCH
                                and not switches_first(p.read_text(encoding="utf-8"))), [])

    def test_a_script_that_needs_no_store_is_not_asked(self):
        modules = self.modules()
        for name in ("tempo_ci.py", "tempo_stack.py", "tempo_notify_channels.py"):
            with self.subTest(name):
                self.assertFalse(reaches_the_store(SCRIPTS / name, modules))

    def test_the_hooks_that_reach_the_store_run_again_at_that_point(self):
        modules = self.modules()
        hooks = [p for p in ENTRIES if p.parent.name == "hooks" and reaches_the_store(p, modules)]
        self.assertEqual({p.name for p in hooks}, {"ask_prompt.py", "guard_push.py", "guard_spawn.py", "guard_write.py", "prompt_list.py", "reorient.py"})
        for path in hooks:
            with self.subTest(path.name):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                self.assertTrue(calls(tree, "tempo_state.hook_dirs"))
                self.assertFalse(calls(tree, "tempo_python.switch"))

    def test_the_scan_finds_a_script_that_does_not_switch(self):
        good = "if __name__ == '__main__':\n    import tempo_python\n    tempo_python.switch()\nimport tempo_state\n"
        self.assertTrue(switches_first(good))
        self.assertFalse(switches_first("import tempo_state\n" + good))
        self.assertFalse(switches_first("import tempo_state\n"))


class PortableSql(unittest.TestCase):
    def test_every_statement_outside_the_sqlite_backend_is_portable(self):
        scripts = [p for folder in ("skills", "hooks") for p in sorted((PLUGIN / folder).rglob("*.py"))]
        self.assertIn("tempo_db.py", [p.name for p in scripts])
        found = [f"{p.name}:{line}: {text}" for p in scripts
                 for line, text in not_portable(p.read_text(encoding="utf-8"), p.name)]
        self.assertEqual(found, [])

    def test_the_scan_reads_the_schema(self):
        source = (PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_db.py").read_text(encoding="utf-8")
        self.assertIn("parent_uid TEXT", [t for _, t in strings(source)])

    def test_every_migration_statement_is_portable(self):
        statements = [s for m in tempo_db.MIGRATIONS for s in m.sql]
        self.assertTrue(statements)
        self.assertEqual([s for s in statements if NOT_PORTABLE.search(s)], [])

    def test_the_scan_finds_each_form(self):
        for bad in ("PRAGMA user_version", "SELECT rowid FROM t", "CREATE TABLE t (a INTEGER PRIMARY KEY AUTOINCREMENT)",
                    "INSERT OR REPLACE INTO t (a) VALUES (?)", "SELECT json_extract(a, '$.b') FROM t",
                    "UPDATE t SET a = datetime('now')", "select rowid from t"):
            with self.subTest(bad):
                self.assertEqual(len(not_portable(f"x = {bad!r}")), 1)
                self.assertEqual(len(not_portable(f"db.run(f{bad!r})")), 1)
        self.assertEqual(len(not_portable("import tempo_db\nx = ' ORDER BY rowid'")), 1)
        self.assertEqual(len(not_portable("x = ' ORDER BY rowid'", "tempo_db.py")), 1)

    def test_the_scan_leaves_the_backend_prose_and_python_alone(self):
        for fine in ("class SqliteBackend:\n    def f(self):\n        self.con.execute('PRAGMA foreign_keys = ON')",
                     "def f():\n    'PRAGMA is for SqliteBackend'", "x = 'the rowid is not used'",
                     "import datetime\nx = datetime.datetime(2026, 1, 1)", "x = 'SELECT a FROM t WHERE b = ?'"):
            with self.subTest(fine):
                self.assertEqual(not_portable(fine), [])


# What names an old control file, or the folder of the registry and the session lists.
# the names of the old files (spec AC-26); what still is a file under the cache (logs, runner.json, dash.json) is none
OLD = re.compile(r"(?<![\w-])(?:state\.json|events\.jsonl|procs\.json|usage\.json|usage\.lock|ledger\.tsv|campaign\.json|"
                 r"digest\.json|held\.json|digest\.lock|waits\b(?=/)|\.claim(?:\.lock)?(?![\w.])|\.state\.lock|"
                 r"\.procs\.lock|watcher[^ /]*\.state|claims\.[^ ]*json|heavy-[^ ]*\.lock)|"
                 r"\bSESSIONS\b|\bREGISTRY\b|\bregistry_dir\b")
IMPORTER = "skills/orchestrator/scripts/tempo_import.py"  # the one file that reads old files: it moves them into the store

# file -> how often it names one without reading or writing it
NAMED_ONLY = {
    "skills/orchestrator/scripts/tempo_dash.py": 1,  # hides an old procs.json, which holds command lines, from the page
    "skills/orchestrator/scripts/tempo_fleet.py": 1,  # whether and since when an unknown folder has a state.json
    "skills/orchestrator/scripts/tempo_report.py": 2,  # a report's snapshot writes copies under these two names
    "skills/orchestrator/scripts/tempo_state.py": 7,  # whether a record's old file is left; tempo_import reads it
}


def old_accesses(path):
    """How often the code of a file names an old file: comments and docstrings are not counted."""
    source = path.read_text(encoding="utf-8")
    if path.suffix != ".py":
        code = re.sub(r"/\*.*?\*/|<!--.*?-->|(?<![:\\])//[^\n]*", "", source, flags=re.S)
        return len(OLD.findall(code))
    tree = ast.parse(source)
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            count += len(OLD.findall(node.value))
        for name in (getattr(node, field, None) for field in ("id", "attr", "name")):
            if isinstance(name, str) and OLD.fullmatch(name):
                count += 1
    return count


def over_the_list(plugin):
    """["<file>: <n> old-file accesses, the list has <m>"] of the scripts, hooks and panel of a plugin folder."""
    found = []
    for folder in ("skills", "hooks"):
        for path in sorted((plugin / folder).rglob("*")):
            if path.suffix not in (".py", ".ts", ".tsx", ".html") or ".test." in path.name:
                continue
            name, n = path.relative_to(plugin).as_posix(), old_accesses(path)
            if name != IMPORTER and n > NAMED_ONLY.get(name, 0):
                found.append(f"{name}: {n} old-file accesses, the list has {NAMED_ONLY.get(name, 0)}")
    return found


DELETES = {"remove", "unlink", "rmdir", "rmtree", "rename", "replace", "move"}  # calls that take a file away


def deletions(source):
    """(function, the text of what is taken away) of each call in `source` that deletes or renames a file."""
    found = []

    def walk(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in DELETES:
            owner = ast.unparse(node.func.value)
            if owner in ("os", "shutil", "tempo_os"):
                found.append((function, ast.unparse(node.args[0])))
            elif node.func.attr != "replace" or len(node.args) == 1:  # str.replace takes two
                found.append((function, owner))
        for child in ast.iter_child_nodes(node):
            walk(child, function)

    walk(ast.parse(source), "")
    return found


class RealFoldersUntouched(unittest.TestCase):
    """Under run_tests.py no test reaches the person's own TEMPO folders."""

    @unittest.skipUnless(os.name != "nt" and any(n.startswith("TEMPO_TEST_JOB_") for n in os.environ),
                         "only a job of run_tests.py has folders of its own")
    def test_every_folder_of_a_job_is_its_own(self):
        import pwd
        import tempo_procs
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        real = [home / ".tempo", home / ".cache" / "tempo", home / ".config" / "tempo"]
        used = [Path.home() / ".tempo", Path.home() / ".cache" / "tempo", tempo_procs.HOME_CACHE,
                tempo_procs.machine_file(), Path(tempo_db.location()["location"]),
                Path(tempo_db.location(leases=True)["location"])]
        for path in used:
            path = path.resolve()
            self.assertFalse([r for r in real if path == r.resolve() or r.resolve() in path.parents], path)


class Python39Syntax(unittest.TestCase):
    def test_every_script_and_hook_is_python_3_9(self):
        for path in sorted([*PLUGIN.glob("skills/**/*.py"), *PLUGIN.glob("hooks/**/*.py")]):
            with self.subTest(path.name):
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 9))


class BackupsStay(unittest.TestCase):
    """A finished Backup is never deleted, moved or changed."""

    def test_only_the_part_file_of_a_backup_is_deleted_or_renamed(self):
        found = deletions((SCRIPTS / "tempo_import.py").read_text(encoding="utf-8"))
        old_files = {("_unlink_old", "path"),  # the recorded old files
                     ("_delete_rows", "path"),  # a lock file this call made
                     ("_finish", "folder"),  # an empty folder of the cache
                     ("_scratch", "folder")}  # the temporary store
        self.assertEqual({(f, what) for f, what in found if what != "part"}, old_files)
        self.assertIn(("_write_backup", "part"), found)

    def test_no_other_script_names_one(self):
        named = [p.name for folder in ("skills", "hooks") for p in sorted((PLUGIN / folder).rglob("*.py"))
                 if any("tempo.db.import" in text for _, text in strings(p.read_text(encoding="utf-8")))]
        self.assertEqual(named, ["tempo_import.py"])

    def test_the_scan_finds_each_form(self):
        source = "def f():\n    os.remove(a)\n    b.unlink()\n    shutil.move(c, d)\n    e.rename(g)\n    s.replace('x', 'y')\n"
        self.assertEqual(deletions(source), [("f", "a"), ("f", "b"), ("f", "c"), ("f", "e")])


def importers(plugin, *modules):
    """The scripts and hooks that import one of `modules`, at any depth of their code."""
    found = []
    for path in sorted([*plugin.glob("skills/**/*.py"), *plugin.glob("hooks/**/*.py")]):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            if any(n.split(".")[0] in modules for n in names):
                found.append(path.name)
                break
    return found


def lock_calls(plugin):
    """(file, function) of each call of tempo_os.lock in the scripts and hooks."""
    found = []

    def walk(node, name, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call) and ast.unparse(node.func) in ("tempo_os.lock", "lock"):
            found.append((name, function))
        for child in ast.iter_child_nodes(node):
            walk(child, name, function)

    for path in sorted([*plugin.glob("skills/**/*.py"), *plugin.glob("hooks/**/*.py")]):
        if path.name != "tempo_os.py":
            walk(ast.parse(path.read_text(encoding="utf-8")), path.name, "")
    return found


class OneAccessModule(unittest.TestCase):
    def test_only_the_backend_opens_a_database(self):
        # tempo_python imports the module, to read its version; the backend takes it from there
        self.assertEqual(importers(PLUGIN, "sqlite3"), ["tempo_python.py"])
        opening = [p.name for p in sorted([*PLUGIN.glob("skills/**/*.py"), *PLUGIN.glob("hooks/**/*.py")])
                   if calls(ast.parse(p.read_text(encoding="utf-8")), "sqlite3.connect")]
        self.assertEqual(opening, ["tempo_db.py"])

    def test_only_the_access_module_reaches_the_store_and_the_importer(self):
        # tempo_import is the importer: it works on the backend itself
        self.assertEqual(importers(PLUGIN, "tempo_db", "tempo_import"), ["tempo_import.py", "tempo_state.py"])

    def test_no_file_lock_is_left_but_the_one_that_makes_a_store(self):
        self.assertEqual([c for c in lock_calls(PLUGIN) if c[0] != "tempo_import.py"], [("tempo_db.py", "_making")])

    def test_no_file_reads_more_old_files_than_listed(self):
        self.assertEqual(over_the_list(PLUGIN), [])

    def test_the_scan_finds_an_added_read(self):
        copy = Path(tempfile.mkdtemp(prefix="tempo-guard-test-"))
        self.addCleanup(shutil.rmtree, copy, True)
        script = Path("skills") / "orchestrator" / "scripts" / "tempo_stale.py"
        (copy / script).parent.mkdir(parents=True)
        shutil.copy(PLUGIN / script, copy / script)
        self.assertEqual(over_the_list(copy), [])
        with open(copy / script, "a", encoding="utf-8") as f:
            f.write('\nopen("state.json")\n')
        (found,) = over_the_list(copy)
        self.assertIn(script.as_posix(), found)

    def test_an_added_read_in_the_access_module_is_found(self):
        copy = Path(tempfile.mkdtemp(prefix="tempo-guard-test-"))
        self.addCleanup(shutil.rmtree, copy, True)
        script = Path("skills") / "orchestrator" / "scripts" / "tempo_state.py"
        (copy / script).parent.mkdir(parents=True)
        shutil.copy(PLUGIN / script, copy / script)
        self.assertEqual(over_the_list(copy), [])
        with open(copy / script, "a", encoding="utf-8") as f:
            f.write('\nopen("state.json")\n')
        (found,) = over_the_list(copy)
        self.assertIn(script.as_posix(), found)

    def test_comments_and_docstrings_are_not_counted(self):
        copy = Path(tempfile.mkdtemp(prefix="tempo-guard-test-"))
        self.addCleanup(shutil.rmtree, copy, True)
        for name, text, n in (("a.py", '"""state.json"""\n# procs.json\ndef f():\n    "events.jsonl"\n', 0),
                              ("b.py", "x = p.SESSIONS\ny = f'{d}/state.json'\n", 2),
                              ("c.tsx", "// state.json\n/* SESSIONS */\nconst u = 'http://x/procs.json'\n", 1)):
            with self.subTest(name):
                (copy / name).write_text(text, encoding="utf-8")
                self.assertEqual(old_accesses(copy / name), n)


if __name__ == "__main__":
    unittest.main()
