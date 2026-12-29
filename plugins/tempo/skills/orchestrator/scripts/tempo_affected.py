#!/usr/bin/env python3
"""TEMPO affected: which tests a change affects, and which test command is a whole folder or suite.

One lookup for everything that runs tests inside a task: tempo_integrate.py, `tempo_config.py bars` and `targets`,
the document checker (Work Order commands), and SHIP (what the PR says about untested files). Import it:

  affected(repo, base, head, *, paths=None, config=None, orders=None, repro=())  -> dict

or call it:

  tempo_affected.py --repo R --base SHA --head REF [--paths P ...] [--cfg CMD] [--order wo-01.md ...]
                    [--repro FILE] [--format text|json]

  --base    the last green commit, the PR below in a stack, or the task's base commit
  --paths   look these files up instead of the diff base..head (the files of a fix, after a rebase)
  --cfg     the config script command (`<cfg>`): tests.always, tests.when, gates.no_code_paths and the commands
  --order   Work Orders whose §5 commands name tests

It prints, per test, `TEST: <file><TAB><group, ...><TAB><the paths that selected it, or ->`. The groups:
  order    a Work Order's §5 names it         repro    the bug's reproduction test
  changed  the change adds or edits it        name     its name matches a changed file (foo.py: test_foo.py)
  import   it directly imports a changed file always   tests.always      when   a tests.when entry whose paths match
then what the PR names:
  SKIPPED: <n> test files import <file>       over 20 (IMPORT_LIMIT) for one file: only that group is left out
  NO-TEST: <file>                             a changed code file no test was found for by name, import or tests.when
  MISSING: <file> (<group>)                   a named test the head does not hold
  REFUSED: <entry> (<key>)                    a tests.always or tests.when entry that is a folder: no step runs one
and last `AFFECTED: <n> tests for <m> changed files`. Everything is read from the commit `head`, never from a working
tree. Imports are read for Python, JavaScript and TypeScript, Dart, Java, Kotlin, Go and C; a test that reaches a
change another way (a contract, an end-to-end test) needs a tests.when entry. Exit 0; 2 on a usage or git error.
Standard library only, plus git.
"""
import argparse
import fnmatch
import json
import posixpath
import re
import shlex
import subprocess
import sys
from pathlib import Path

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

IMPORT_LIMIT = 20
TEST_GLOBS = ["*_test.*", "*.test.*", "*.spec.*", "test_*.py", "*Test.java", "*Test.kt"]  # files a runner runs
# What follows the test marker in a file a runner runs: one code extension. Not a snapshot, a generated mock or data.
MARKED = re.compile(r"(?:_test|\.test|\.spec)\.(?!(?:snap|jsonc?|ya?ml|toml|txt|mdx?|csv|tsv|xml|html?|s?css|lock|map|out|log|golden|"
                    r"orig|bak|png|jpe?g|gif|svg|webp|pdf|zip|gz|bin|dat|db)$)[A-Za-z]\w*$", re.I)
PACKAGE_MARKERS = ["pubspec.yaml", "package.json", "go.mod", "Cargo.toml", "pyproject.toml", "pom.xml", "build.gradle", "build.gradle.kts"]
MANIFESTS = set(PACKAGE_MARKERS) | {"pubspec.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb",
                                    "Cargo.lock", "go.sum", "uv.lock", "poetry.lock", "requirements.txt", "Gemfile.lock",
                                    "settings.gradle", "settings.gradle.kts", "gradle-wrapper.properties", ".fvmrc", ".nvmrc", ".tool-versions"}
# Paths no build, lint or test reads: a diff made only of these runs BARS: NONE. gates.no_code_paths adds to it.
# Under docs/ only text and images: a docs site's config, components and .mdx pages are code.
NO_CODE_PATHS = ["*.md", "docs/*.rst", "docs/*.txt", "docs/*.adoc", "*.png", "*.jpg", "*.jpeg", "*.gif", "*.svg", "*.webp", "*.ico", "LICENSE", "LICENSE.*"]


class Fail(Exception):
    pass


# ---------- paths ----------

def fnmatch_path(rel, pattern):
    return fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(rel, pattern.rstrip("/") + "/*")


def matches(rel, pattern, anchored=False):
    """A config glob or `re:` regex on a repo path. Not anchored: it also matches the path's tail (Path.match)."""
    if pattern.startswith("re:"):
        return re.search(pattern[3:], rel) is not None
    return (not anchored and Path(rel).match(pattern)) or fnmatch_path(rel, pattern)


def is_test(rel, globs=None):
    """Whether a runner runs this file. The default globs also match what tools write next to a test: that is none."""
    name = rel.rsplit("/", 1)[-1]
    if globs in (None, TEST_GLOBS) and ("__snapshots__/" in rel or (re.search(r"_test\.|\.test\.|\.spec\.", name) and not MARKED.search(name))):
        return False
    return any(matches(rel, g) or (("/" not in g) and fnmatch_path(name, g)) for g in globs or TEST_GLOBS)


def packages_in(files, markers=None):
    markers = set(markers or PACKAGE_MARKERS)
    return {f.rpartition("/")[0] for f in files if f.rpartition("/")[2] in markers}


def package_of(rel, packages):
    """The deepest package folder that holds rel ('' for the repo root, or when no package holds it)."""
    return max((p for p in packages if p and rel.startswith(p + "/")), key=len, default="")


def as_list(value):
    return [value] if isinstance(value, str) else list(value or [])


def no_code(config, paths):
    """True when paths is not empty and every path is outside code: in the no-code set and in no gates.full_paths glob."""
    gates = config.get("gates") or {}
    docs = config.get("docs")
    home = docs.get("home") if isinstance(docs, dict) else None
    pats = NO_CODE_PATHS + as_list(gates.get("no_code_paths")) + ([f"{home}/.acks.json"] if home else [])
    full = as_list(gates.get("full_paths"))
    return bool(paths) and all(any(matches(f, p) for p in pats) and not any(matches(f, p) for p in full) for f in paths)


def build_reason(config, paths):
    """Why an integrate of these paths runs the build, or None. The typecheck stands in for it otherwise."""
    full = as_list((config.get("gates") or {}).get("full_paths"))
    for p in paths:
        if p.rpartition("/")[2] in MANIFESTS or any(matches(p, g) for g in full):
            return f"{p} changed"
    code = [p for p in paths if not is_test(p) and not no_code(config, [p])]
    return "no commands.typecheck" if (code or not paths) and not (config.get("commands") or {}).get("typecheck") else None


# ---------- git ----------

def git(repo, *args, ok=(0,), stdin=None):
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True, input=stdin)
    if r.returncode not in ok:
        err = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Fail(f"git {args[0]}: {err[-1] if err else 'failed'}")
    return r.stdout


def names(raw):
    return [x for x in raw.decode("utf-8", "replace").split("\0") if x]


def changed(repo, base, head):
    """Every path that differs, deleted ones and both sides of a rename included."""
    return names(git(repo, "diff", "--name-only", "--no-renames", "-z", base, head, "--"))


def files_at(repo, ref):
    return names(git(repo, "ls-tree", "-r", "-z", "--name-only", "--full-tree", ref))


def read_at(repo, ref, paths):
    """{path: text} of the files at ref; a path it does not hold is left out."""
    paths = [p for p in dict.fromkeys(paths) if "\n" not in p]
    if not paths:
        return {}
    raw = git(repo, "cat-file", "--batch", stdin="".join(f"{ref}:{p}\n" for p in paths).encode("utf-8"))
    out, at = {}, 0
    for p in paths:
        end = raw.index(b"\n", at)
        head = raw[at:end].split(b" ")
        at = end + 1
        if head[-1] == b"missing":
            continue
        size = int(head[-1])
        if head[-2] == b"blob":
            out[p] = raw[at:at + size].decode("utf-8", "replace")
        at += size + 1
    return out


def mention(repo, ref, words, globs):
    """The test files at ref whose text holds one of words: the only ones an import search has to read."""
    out, words = set(), sorted(w for w in words if w)
    for i in range(0, len(words), 100):
        flags = [x for w in words[i:i + 100] for x in ("-e", w)]
        raw = git(repo, "grep", "-z", "-l", "-I", "-F", "--full-name", *flags, ref, "--", *[":(top)*" + g.lstrip("*") for g in globs], ok=(0, 1))
        out |= {n[len(ref) + 1:] for n in names(raw)}
    return out


# ---------- the groups ----------

def by_name(path, tests, sources, packages):
    """The tests named after a source file, in its package: foo_test, test_foo, foo.test, FooTest, and the split
    foo_<area>_test unless foo_<area> is a source file of its own. tests, sources: {package: {stem: [files]}}."""
    stem, pkg = path.rpartition("/")[2].split(".")[0], package_of(path, packages)
    mine, own, out = tests.get(pkg, {}), sources.get(pkg, {}), []
    for name, files in mine.items():
        area = name[:-5] if name.endswith("_test") else name[5:] if name.startswith("test_") else None
        if name in (stem, f"{stem}Test") or area == stem or (area and area.startswith(stem + "_") and area not in own):
            out += files
    return out


FAMILY = {ext: fam for fam, exts in {
    "py": "py pyi", "js": "js jsx ts tsx mjs cjs mts cts vue svelte json css scss", "dart": "dart",
    "java": "java kt groovy scala", "go": "go", "c": "c cc cpp cxx h hh hpp hxx m mm"}.items() for ext in exts.split()}
JS_EXT = re.compile(r"\.(?:[jt]sx?|[mc][jt]s|vue|svelte|json|s?css)$")
INDEXES = {"index", "__init__", "mod", "main"}


def family(path):
    return FAMILY.get(path.rpartition(".")[2].lower()) if "." in path.rpartition("/")[2] else None


def noext(path):
    return re.sub(r"\.[^./]+$", "", path)


def keys_of(path):
    """What an import may name a file by: its path without extension, and its folder for an index file."""
    key = noext(path)
    return {key, posixpath.dirname(key)} if posixpath.basename(key) in INDEXES else {key}


def imports(test, text, named):
    """What a test imports, as (how, value): `at` a path without extension, `tail` the end of one, `dir` a folder, and
    `under` the end of a folder. named: {package name: its folder}."""
    fam, here, out = family(test), posixpath.dirname(test), []
    near = lambda spec: posixpath.normpath(posixpath.join(here, spec))
    if fam == "py":
        for dots, mod, group, line in re.findall(r"^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+(?:\(([^)]*)\)|(.*))", text, re.M):
            path = mod.replace(".", "/")
            wanted = [w for part in re.sub(r"#.*", "", group or line).split(",") if (w := part.strip().split(" ")[0].strip("\\\n\t "))]
            root = near("/".join([".."] * (len(dots) - 1) + [path]) or ".") if dots else path
            how = "at" if dots else "tail"
            out += [(how, root)] + [(how, posixpath.normpath(f"{root}/{w}")) for w in wanted if w != "*"]
        for line in re.findall(r"^[ \t]*import[ \t]+([\w., \t]+)", text, re.M):
            out += [("tail", part.strip().split(" ")[0].replace(".", "/")) for part in line.split(",") if part.strip()]
    elif fam == "js":
        for spec in re.findall(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*|\b(?:jest|vi)\.\w+\(\s*)["']([^"'\n]+)["']""", text):
            for s in {spec, JS_EXT.sub("", spec)}:
                if s.startswith("."):
                    out.append(("at", near(s)))
                    continue
                parts = s.split("/")
                name = "/".join(parts[:2]) if s.startswith("@") and len(parts) > 1 else parts[0]
                if name in named:
                    rest = s[len(name) + 1:]
                    out += [("at", posixpath.join(named[name], *mid, rest or "index")) for mid in ((), ("src",), ("lib",))]
                elif re.match(r"[@~#][\w-]*/", s):  # an alias such as @/ or @app/
                    out.append(("tail", s.split("/", 1)[1]))
                elif "/" in s:
                    out.append(("tail", s))
    elif fam == "dart":
        for spec in re.findall(r"""^\s*(?:import|export)\s+["']([^"'\n]+)["']""", text, re.M):
            m = re.match(r"package:([^/]+)/(.+)", spec)
            if m and m.group(1) in named:
                out.append(("at", noext(posixpath.join(named[m.group(1)], "lib", m.group(2)))))
            elif ":" not in spec:
                out.append(("at", noext(near(spec))))
    elif fam == "java":
        for spec, star in re.findall(r"^\s*import\s+(?:static\s+)?([\w.]+?)(\.\*)?\s*(?:as\s+\w+\s*)?;?\s*$", text, re.M):
            path = spec.replace(".", "/")
            out += [("tail", path), ("tail", posixpath.dirname(path))] + ([("under", path)] if star else [])
    elif fam == "go":
        out.append(("dir", here))  # a Go test compiles with its folder's package
        blocks = re.findall(r'^import\s+(?:[\w.]+\s+)?("[^"]+")', text, re.M) + re.findall(r"^import\s*\((.*?)^\)", text, re.M | re.S)
        for spec in re.findall(r'"([^"]+)"', "\n".join(blocks)):
            for mod, folder in named.items():
                if spec == mod or spec.startswith(mod + "/"):
                    out.append(("dir", posixpath.normpath(posixpath.join(folder, spec[len(mod) + 1:]))))
    elif fam == "c":
        for spec in re.findall(r'^\s*#\s*(?:include|import)\s+"([^"]+)"', text, re.M):
            out += [("at", noext(near(spec))), ("tail", noext(spec))]
    return [(how, "" if v == "." else v) for how, v in out if v]


def package_names(repo, head, files):
    """{package name: folder} from the package files, for imports that name a package of the repo."""
    out = {}
    for path, text in read_at(repo, head, [f for f in files if f.rpartition("/")[2] in ("package.json", "pubspec.yaml", "go.mod")]).items():
        name = re.search(r'^\s*"name"\s*:\s*"([^"]+)"' if path.endswith(".json") else r"^name:\s*['\"]?([\w-]+)" if path.endswith(".yaml")
                         else r"^module\s+(\S+)", text, re.M)
        if path.endswith(".json"):
            try:
                data = json.loads(text)
                value = data.get("name") if isinstance(data, dict) else None
            except ValueError:
                value = None
        else:
            value = name.group(1) if name else None
        if isinstance(value, str) and value:
            out[value] = posixpath.dirname(path)
    return out


def importers(repo, head, paths, files, packages, globs, most=None):
    """{changed path: the test files that directly import it}. globs ["*"]: every file that does. most: read no more
    files than this, those in the packages of paths first."""
    wanted = [p for p in paths if family(p)]
    if not wanted:
        return {}
    words = set()
    for p in wanted:
        stem = posixpath.basename(noext(p))
        words.add(stem)
        if stem in INDEXES or family(p) in ("java", "go"):
            words.add(posixpath.basename(posixpath.dirname(p)))
    named = package_names(repo, head, files) if {family(p) for p in wanted} & {"js", "dart", "go"} else {}
    folders = {posixpath.normpath(posixpath.join(d, sub)): n for n, d in named.items() for sub in ("", "src", "lib")}
    words |= {folders[posixpath.dirname(p) or "."] for p in wanted if (posixpath.dirname(p) or ".") in folders}
    hold = {f for f in mention(repo, head, words, globs) if is_test(f, globs)}
    dirs = {posixpath.dirname(p) for p in wanted if family(p) == "go"}
    hold |= {f for f in files if family(f) == "go" and posixpath.dirname(f) in dirs and is_test(f, globs)}
    if most and len(hold) > most:
        near = {package_of(p, packages) for p in wanted}
        hold = sorted(hold, key=lambda f: (package_of(f, packages) not in near, f))[:most]
    keys, tails = {}, {}  # every key of every file, to prefer the test's own package when a short name is not unique
    for p in wanted:
        for k in keys_of(p):
            keys.setdefault(k, []).append(p)
    for f in {*files, *wanted}:
        for k in keys_of(f):
            tails.setdefault(posixpath.basename(k), []).append((k, f))
    out = {p: set() for p in wanted}
    for test, text in read_at(repo, head, hold).items():
        fam, pkg = family(test), package_of(test, packages)
        for how, value in set(imports(test, text, named)):
            if how == "at":
                hits = keys.get(value, [])
            elif how == "tail":
                found = [f for k, f in tails.get(posixpath.basename(value), []) if (k == value or k.endswith("/" + value)) and family(f) == fam]
                hits = [f for f in found if package_of(f, packages) == pkg] or found
            else:
                hits = [p for p in wanted if (d := posixpath.dirname(p)) == value or (how == "under" and d.endswith("/" + value))]
            for p in hits:
                if p in out and p != test and family(p) == fam:
                    out[p].add(test)
    return out


def affected(repo, base, head, *, paths=None, config=None, orders=None, repro=(), globs=None, limit=IMPORT_LIMIT):
    """The tests a change affects, each with the groups that selected it.

    base, head  commits: the last green one (or the PR below, or the task's base) and the one to test
    paths       the changed files, instead of the diff base..head
    config      the merged config (`tempo_config.py resolve`): tests.always, tests.when, gates.no_code_paths
    orders      the test files Work Orders name (tests_in); repro: the bug's reproduction test
    Returns {"base", "head", "paths", "tests": [{"test", "groups", "because"}], "skipped": [{"path", "tests"}],
    "untested": [path], "missing": [{"test", "group"}], "refused": [{"entry", "key"}]}; because: the changed paths."""
    config = config or {}
    head = git(repo, "rev-parse", "--verify", f"{head}^{{commit}}").decode().strip()
    paths = list(dict.fromkeys(changed(repo, base, head) if paths is None else paths))
    files, globs = files_at(repo, head), globs or TEST_GLOBS
    present, packages = set(files), packages_in(files)
    tests, sources = {}, {}
    for f in files:
        kind = tests if is_test(f, globs) else sources
        kind.setdefault(package_of(f, packages), {}).setdefault(f.rpartition("/")[2].split(".")[0], []).append(f)
    out = {"base": base, "head": head, "paths": paths, "tests": [], "skipped": [], "untested": [], "missing": [], "refused": []}
    picked = {}

    def add(test, group, because=None):
        if test not in present:
            if group in ("order", "repro", "always", "when"):
                out["missing"].append({"test": test, "group": group})
            return
        groups, why = picked.setdefault(test, ([], []))
        groups += [] if group in groups else [group]
        why += [] if because is None or because in why else [because]

    folder = lambda p: p.endswith("/") or any(f.startswith(p.rstrip("/") + "/") for f in files)
    for t in orders or ():
        add(t, "order")
    for t in as_list(repro):
        add(t, "repro")
    code = [p for p in paths if not no_code(config, [p])]
    known = set()
    for p in code:
        if is_test(p, globs):
            add(p, "changed", p)
            known.add(p)
        else:
            for t in by_name(p, tests, sources, packages):
                add(t, "name", p)
                known.add(p)
    for p, found in importers(repo, head, code, files, packages, globs).items():
        if found:
            known.add(p)
        if len(found) > limit:
            out["skipped"].append({"path": p, "tests": len(found)})
            continue
        for t in sorted(found):
            add(t, "import", p)
    settings = config.get("tests") or {}
    entries = [("always", t, None) for t in as_list(settings.get("always"))]
    for entry in settings.get("when") or []:
        for p in [p for p in paths if any(matches(p, g) for g in as_list(entry.get("paths")))]:
            known.add(p)
            entries += [("when", t, p) for t in as_list(entry.get("run"))]
    for group, t, p in entries if code or not paths else [e for e in entries if e[0] == "when"]:
        if folder(t):
            line = {"entry": t, "key": f"tests.{group}"}
            out["refused"] += [] if line in out["refused"] else [line]
        else:
            add(t, group, p)
    out["missing"] = [m for i, m in enumerate(out["missing"]) if m not in out["missing"][:i]]
    out["untested"] = [p for p in code if p in present and p not in known and p.rpartition("/")[2] not in MANIFESTS]
    out["tests"] = [{"test": t, "groups": g, "because": w} for t, (g, w) in picked.items()]
    return out


# ---------- commands ----------

EXPORT = re.compile(r"^\s*export\s[^;]*;\s*")  # the env prefix `tempo_config.py cmd` prints
PLACEHOLDER = re.compile(r"(?<!\$)\{(?:package|pattern|tests|files|module|worktree)\}|\{\{|<[A-Za-z][\w -]*>")
FILE = re.compile(r".\.[A-Za-z]\w*(?:::.*|:\d+)?$")  # a_test.dart, test_a.py::test_b, a_test.dart:12
RUNNERS = [re.compile(rx + r"(?= )") for rx in (  # matched against the command with a space at its end
    r"(?:\S*/)?python[\d.]*(?: -[A-Za-z]+)* -m (?:pytest|unittest)", r"(?:\S*/)?(?:pytest|py\.test|nosetests|phpunit|rspec|ctest|tox|nox)",
    r"(?:\S*/)?(?:flutter|dart|go|cargo|swift|dotnet|deno|bun|melos|playwright|cypress|ng) (?:run )?test\S*",
    r"(?:\S*/)?(?:npm|pnpm|yarn)(?: (?:-C|--dir|--prefix|--filter|--cwd) \S+)* (?:run |-r |--recursive )*(?:test\S*|t|tst)",
    r"(?:\S*/)?(?:jest|vitest(?: run)?|mocha|ava|karma start)",
    r"(?:\S*/)?(?:mvnw?|gradlew?)(?: \S+)*? (?:\S*:)?(?:test\w*|\w+Test|verify|check)", r"make (?:\S*[-_:])?tests?(?:[-_:]\S*)?")]
WRAPPERS = re.compile(r"^(?:(?:[A-Z_][A-Z0-9_]*=\S*|env|time|fvm(?: exec)?|npx(?: --yes)?|bunx|pnpm exec|pnpm dlx|yarn exec|uv run(?: --\S+(?: [\w.=]+(?= -| pytest| python))?)*|poetry run|pipenv run|bundle exec|rbenv exec) )+")
FILTER = re.compile(r"^(?:-k|-t|-g|-m|-run|--run|--grep|--name|--plain-name|--test-name-pattern|--testNamePattern|--testPathPattern\S*|--filter|--tests|-Dtest|-Dit\.test|--example)(?:=.+)?$")
VALUED = {"-c", "--config", "-j", "--concurrency", "--reporter", "--platform", "-d", "--device-id", "-p", "--project", "--maxfail",
          "-w", "--workers", "--maxWorkers", "--timeout", "-C", "--dir", "--prefix", "--cwd", "--filter", "--rootdir", "-W", "--tb", "-o"}
RUN_LINE = re.compile(r"\s*[-*]\s+(?:SLOW\s+)?`")


def bare(cmd):
    """A command without the env prefix `tempo_config.py cmd` prints."""
    return EXPORT.sub("", cmd or "").strip()


def steps(cmd):
    """[(words, folder it runs in)] for each `&&` or `;` part of a shell line. ValueError on an open quote."""
    lexer = shlex.shlex(bare(cmd), posix=True, punctuation_chars="&;|")
    lexer.whitespace_split, lexer.commenters = True, ""
    out, words, at = [], [], ""
    for w in [*lexer, ";"]:
        if set(w) <= set("&;|"):
            if words[:1] in (["cd"], ["pushd"]) and len(words) > 1:
                at = posixpath.normpath(posixpath.join(at, words[-1]))
            elif words:
                out.append((words, "" if at == "." else at))
            words = []
        else:
            words.append(w)
    return out


def tests_in(cmd, files, globs=None):
    """The test files of the repo a command names, whatever folder or package option it names them from."""
    files, out = files if isinstance(files, (set, dict)) else set(files), []
    try:
        parts = steps(cmd)
    except ValueError:
        return []
    for words, at in parts:
        roots = [at] + [posixpath.normpath(posixpath.join(at, w)) for w in words if not w.startswith("-") and not FILE.search(w)]
        for w in words:
            w = re.split(r"::|:\d", w.partition("=")[2] if w.startswith("-") else w)[0]
            tries = [w] if FILE.search(w) else []
            if re.fullmatch(r"\w+(?:\.\w+)*", w):  # python -m unittest tests.test_a.Class.test_b
                dotted = w.split(".")
                tries += ["/".join(dotted[:i]) + ".py" for i in range(len(dotted), 0, -1)]
            hit = next((p for t in tries for r in roots if (p := posixpath.normpath(posixpath.join(r, t))) in files), None)
            if hit and is_test(hit, globs) and hit not in out:
                out.append(hit)
    return out


def runner(words):
    """(the command line without its launcher, the words after a known test runner or None). One word stays one word."""
    line = WRAPPERS.sub("", " ".join(w.replace(" ", "\x01") or "\x01" for w in words))
    m = max((m for rx in RUNNERS if (m := rx.match(line + " "))), key=lambda m: m.end(), default=None)
    return line, line[m.end():].split() if m else None


def picks_names(line, rest):
    """Whether a runner's words choose tests by name. Maven and Gradle take theirs on either side of the task."""
    if re.search(r"\s-(?:Dtest|Dit\.test)=\S|\s--tests\s+\S", line):
        return True
    return any(name_flag(w, value) and ("=" in w or value) for w, value in zip(rest, [*rest[1:], ""]))


def name_flag(w, value):
    return bool(FILTER.match(w)) or (w == "-p" and bool(FILE.search(value))) or (w == "-n" and not re.fullmatch(r"\d+|auto|logical", value))


def whole_run(cmd, config=None, files=None):
    """Why a command is a whole folder, package or suite of tests, or None. It is one when it is commands.test or a
    target's whole command, or runs a known test runner with no test file and no name filter, or with a folder.
    files: the repo's files, when known, so a folder without a trailing slash is seen for certain."""
    config = config or {}
    flat = lambda c: " ".join(bare(c).split())
    suites = {flat(c): n for n, c in [("commands.test", (config.get("commands") or {}).get("test"))] +
              [(f"target {t.get('name')}", t.get("command")) for t in config.get("targets") or []] if c}
    if flat(cmd) in suites:
        return f"the whole suite ({suites[flat(cmd)]})"
    try:
        parts = steps(cmd)
    except ValueError:
        return None
    one = [flat(c) for c in ((config.get("commands") or {}).get(n) for n in ("test_one", "test_local")) if c]
    for words, at in parts:
        line, rest = runner(words)
        if rest is None:
            hit = next((h for t in one if (h := aimed(t, flat(cmd)))), None)
            if hit and is_folder(hit, at, files):
                return f"the whole folder {hit}"
            continue
        if picks_names(line, rest):
            continue
        named, folder, skip = False, None, False
        for w in rest:
            if skip:
                skip = False
            elif w.startswith("-"):
                skip = w in VALUED or w == "-n"
            elif is_folder(w, at, files):
                folder = folder or w
            elif w != "discover":
                named = True
        if folder:
            return f"the whole folder {folder}"
        if not named:
            return "a test runner with no test file and no name filter"
    return None


def filtered(cmd):
    """Whether a command picks tests by name, so that it does not run its files whole."""
    try:
        parts = [runner(words) for words, _ in steps(cmd)]
    except ValueError:
        return False
    return "::" in cmd or any(rest is not None and picks_names(line, rest) for line, rest in parts)


def is_folder(word, at, files):
    """Whether a runner's argument is a folder: test/, ./..., or a name that is one in the repo."""
    if word.endswith(("/", "...")) or word in (".", "test", "tests", "spec", "__tests__", "integration_test"):
        return True
    if FILE.search(word) or "::" in word:
        return False
    if files is None:
        return "/" in word
    path = posixpath.normpath(posixpath.join(at, word))
    return any(f.startswith(path + "/") for f in files)


def aimed(template, cmd):
    """What fills {pattern} or {tests} of a test-one template in cmd, or None."""
    parts = re.split(r"\{(\w+)\}", template)
    if not {"pattern", "tests"} & set(parts[1::2]):
        return None
    rx = "".join((r"(?P<it>.+)" if x in ("pattern", "tests") and x == next(y for y in parts[1::2] if y in ("pattern", "tests")) else r"\S+")
                 if i % 2 else re.escape(x) for i, x in enumerate(parts))
    m = re.fullmatch(rx, cmd)
    return m.group("it") if m else None


def order_lines(text):
    """The lines of a Work Order's §5: [(line number, kind, command or text)]. Kinds: RUN and SLOW (one runnable
    command), CI (a test only CI can run), LIVE (the builder's and QA's), NIL, and BAD (not one command)."""
    out, inside, prose = [], False, False  # prose: under a LIVE or CI line, whose indented lines run nothing here
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            inside, prose = bool(re.match(r"## 5\b", line)), False
            continue
        if not inside or not line.strip() or (prose and re.match(r"\s+[^-*\s]", line)):
            continue
        m = re.match(r"\s*[-*]\s+(LIVE|CI|NIL)\b:?\s*(.*)|()\s*(?:NIL)\.?\s*$", line)
        if m and m.group(1) is None:
            continue
        prose = bool(m) and m.group(1) != "NIL"
        spans = re.findall(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", line)
        if m:
            out.append((n, m.group(1), m.group(2).strip()))
        elif len(spans) == 1 and RUN_LINE.match(line):
            out.append((n, "SLOW" if re.match(r"\s*[-*]\s+SLOW\b", line) else "RUN", spans[0][1].strip()))
        else:  # none or two commands, a numbered line, a fence
            out.append((n, "BAD", line.strip()))
    return out


def not_runnable(cmd, config=None, files=None):
    """Why a Work Order's command cannot be run as it is written, or None."""
    try:
        if not steps(cmd):
            return "it holds no command"
    except ValueError as e:
        return f"the shell cannot read it ({str(e).lower()})"
    m = PLACEHOLDER.search(cmd)
    if m:
        return f"it holds the placeholder {m.group(0)}"
    why = whole_run(cmd, config, files)
    return f"it runs {why}; name the test files, or filter by test name" if why else None


# ---------- command line ----------

def lines(found):
    out = [f"TEST: {t['test']}\t{', '.join(t['groups'])}\t{', '.join(t['because']) or '-'}" for t in found["tests"]]
    return out + notes(found) + [f"AFFECTED: {len(found['tests'])} tests for {len(found['paths'])} changed files"]


def notes(found):
    """What the lookup left out, one line each: the report and the PR name these."""
    return ([f"SKIPPED: {s['tests']} test files import {s['path']}" for s in found["skipped"]] +
            [f"NO-TEST: {p}" for p in found["untested"]] +
            [f"MISSING: {m['test']} ({m['group']})" for m in found["missing"]] +
            [f"REFUSED: {r['entry']} ({r['key']}): a whole folder" for r in found["refused"]])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", default=".")
    p.add_argument("--base", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--paths", nargs="*")
    p.add_argument("--cfg")
    p.add_argument("--order", action="append", default=[])
    p.add_argument("--repro", action="append", default=[])
    p.add_argument("--format", choices=["text", "json"], default="text")
    a = p.parse_args(argv)
    try:
        config = {}
        if a.cfg:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import tempo_os
            r = subprocess.run([*tempo_os.split(a.cfg), "resolve", "--format", "json", "--repo", a.repo], capture_output=True, text=True, encoding="utf-8")
            if r.returncode:
                raise Fail(f"config: {(r.stderr.strip() or r.stdout.strip() or 'failed').splitlines()[-1]}")
            config = json.loads(r.stdout)["config"]
        files = set(files_at(a.repo, a.head)) if a.order else set()
        named = [t for o in a.order for _, kind, cmd in order_lines(Path(o).read_text(encoding="utf-8"))
                 if kind in ("RUN", "SLOW") for t in tests_in(cmd, files)]
        found = affected(a.repo, a.base, a.head, paths=a.paths, config=config, orders=named, repro=a.repro)
    except (Fail, OSError) as e:
        print(f"tempo_affected: {e}", file=sys.stderr)
        return 2
    print(json.dumps(found, indent=2, ensure_ascii=False) if a.format == "json" else "\n".join(lines(found)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
