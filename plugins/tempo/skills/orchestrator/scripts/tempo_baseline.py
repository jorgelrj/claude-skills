#!/usr/bin/env python3
"""TEMPO baseline: which tests already fail on the base commit.

A failure the base branch has too does not stop a task. tempo_integrate.py runs a failing test (or a red platform
target, typecheck, lint or build) once on the base commit, records what fails there, and every later task on the same
base commit reuses it. The comparison is by name, done by this script, not by hand. failed_names reads the names of
the failing tests from a run's log, problems the error lines of a check.

Cache: <repo>/.tempo/baselines/<base commit, 12 chars>/<target>.tsv
  ran<TAB><test file>                 a test file run on the base
  fail<TAB><test file><TAB><test name>  a failure on the base ("*" as the name: the file failed to load)
tempo_integrate.py keeps its own in tests.tsv, with the command in place of the test file for a check.

Failure lists (--failures, --head) are text files with one failure per line:
  <test file><TAB><test name>       (or just <test file> when the whole file failed or did not load)

Usage: tempo_baseline.py <command> [args]
  path     --repo R --base SHA --target NAME        print the cache path (creates its folder)
  missing  CACHE --tests T [T ...]                  print the test files not yet run on the base
  record   CACHE --tests T [T ...] --failures FILE  add a base run of those files and its failures
  compare  CACHE --head FILE [--tests T ...]        NEW / FIXED / STILL against the base; exit 1 if NEW
Exit 0 ok, 1 new failures (compare) or error.
"""
import argparse
import re
import sys
from pathlib import Path

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")


def read_cache(path):
    ran, fails = set(), set()
    p = Path(path)
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if parts[0] == "ran" and len(parts) >= 2:
                ran.add(parts[1].strip())
            elif parts[0] == "fail" and len(parts) >= 3:
                fails.add((parts[1].strip(), parts[2].strip()))
    return ran, fails


def read_failures(path):
    out = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        f, _, name = line.partition("\t")
        out.add((f.strip(), name.strip() or "*"))
    return out


def cache_path(repo, base, target):
    d = Path(repo).resolve() / ".tempo" / "baselines" / base[:12]
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{target}.tsv"


def record(cache, tests, failures):
    """Add a base run of these files and its failures {(file, name)}. Returns (files added, failures added)."""
    ran, fails = read_cache(cache)
    fresh, new = [t for t in dict.fromkeys(tests) if t not in ran], sorted(set(failures) - fails)
    lines = [f"ran\t{t}" for t in fresh] + [f"fail\t{f}\t{n}" for f, n in new]
    if lines:
        with open(cache, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    return len(fresh), len(new)


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
NAMES = [re.compile(rx) for rx in (
    r"(?:FAILED|ERROR) (\S+\.py(?:::.+?)?)(?: - .*)?",               # pytest
    r"(?:FAIL|ERROR): (\S+ \([\w.]+\))",                            # unittest
    r"\d+:\d+ \+\d+(?: ~\d+)?(?: -\d+)?: (.+) \[E\]",               # flutter, dart
    r"\s*● (.+ › .+)", r"\s*(?:FAIL|×|✗|✖)\s+(.+?)(?:\s+\d+ ?m?s)?",  # jest, vitest
    r"\s*--- FAIL: (\S+)(?: \(.*\))?",                              # go
    r"\s+\d+\) (.+)", r"not ok \d+ (?:- )?(.+)",                    # mocha, TAP
    r"\[ERROR\]\s+([A-Z][\w$.]*[.#:]\w+)(?::\d+)?\b.*", r"(\S.* > .+) FAILED",  # Maven, Gradle
    r"test (\S+) \.\.\. FAILED")]                                  # cargo


def tidy(name):
    """The same name in two trees: no folder before a file name, no time, no tab."""
    name = re.sub(r"(?:[A-Za-z]:)?[\w.@~+-]*[/\\](?:[^\s/\\]+[/\\])*", "", name)
    return re.sub(r"\s+", " ", re.sub(r"\(?\b\d+(?:\.\d+)? ?m?s\b\)?", "", name)).strip()


def failed_names(text):
    """The names of the failing tests a run's log gives, for the common runners; empty when it names none."""
    out = set()
    for line in text.splitlines():
        line = ANSI.sub("", line).split("\r")[-1].rstrip()
        m = next((m for rx in NAMES if (m := rx.fullmatch(line))), None)
        if m and tidy(m.group(1)):
            out.add(tidy(m.group(1)))
    return out


WRONG = re.compile(r"error|warning|fail|✗|✘|✖", re.I)
TOTAL = re.compile(r"[^\w#]*(?:found )?# (?:problem|error|warning)s?(?=[\s.,(]*(?:$|#|(?:in|and|found|generated|total)\b))", re.I)
AMOUNT = re.compile(r"(?<=due to )# previous errors?(?:; # warnings? emitted)?|(?<=generated )# warnings?|"  # cargo's counts
                    r"(?<= in )(?:#[hm] )*#(?:\.#)?m?s$")  # Gradle's time


def problems(text, root="", every=False):
    """The error lines of a check (typecheck, lint, build), with no line numbers, so two trees can be compared.
    An indented line below a file name (ESLint) gets that name in front, the n-th equal line ` (n)` at its end, so one
    more error of a kind the base has is new. The totals (`Found 2 errors`) are left out. every: all lines, not only those
    that hold a word such as `error`, for a tool that names a problem without one (`a.py:1:1: F401 ...`)."""
    seen, file = {}, ""
    for line in text.splitlines():
        line = ANSI.sub("", line).split("\r")[-1].replace(str(root), "") if root else ANSI.sub("", line).split("\r")[-1]
        if not line[:1].isspace():
            alone = re.fullmatch(r"(?:[A-Za-z]:)?[^:]+\.[A-Za-z]\w*:?", line.rstrip()) and (
                not re.search(r"\s", line.strip()) or (line[0] in "/\\" and not WRONG.search(line)))
            file = line.strip().rstrip(":") + ": " if alone else ""
            if alone and not every:
                continue
        name = re.sub(r"\s+", " ", re.sub(r"\b\d+", "#", line)).strip()
        name = AMOUNT.sub("#", name)
        if name and (every or WRONG.search(line)) and not TOTAL.match(name):
            seen[file + name] = seen.get(file + name, 0) + 1
    return {name if n == 0 else f"{name} ({n + 1})" for name, times in seen.items() for n in range(times)}


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_baseline.py", description="TEMPO platform-target baselines")
    sp = p.add_subparsers(dest="cmd", required=True)
    pa = sp.add_parser("path"); pa.add_argument("--repo", default="."); pa.add_argument("--base", required=True); pa.add_argument("--target", required=True)
    mi = sp.add_parser("missing"); mi.add_argument("cache"); mi.add_argument("--tests", nargs="+", required=True)
    rc = sp.add_parser("record"); rc.add_argument("cache"); rc.add_argument("--tests", nargs="+", required=True); rc.add_argument("--failures", required=True)
    co = sp.add_parser("compare"); co.add_argument("cache"); co.add_argument("--head", required=True); co.add_argument("--tests", nargs="*")
    a = p.parse_args(argv)

    if a.cmd == "path":
        print(cache_path(a.repo, a.base, a.target)); return 0

    ran, fails = read_cache(a.cache)
    if a.cmd == "missing":
        for t in a.tests:
            if t not in ran:
                print(t)
        return 0

    if a.cmd == "record":
        files, failures = record(a.cache, a.tests, read_failures(a.failures))
        print(f"BASELINE: {a.cache}  RAN: +{files}  FAILURES: +{failures}")
        return 0

    if a.cmd == "compare":
        head = read_failures(a.head)
        scope = set(a.tests) if a.tests else None
        unrun = sorted({f for f, _ in head if f not in ran} | ({t for t in scope if t not in ran} if scope else set()))
        if unrun:
            print("NOT IN BASELINE: " + " ".join(unrun) + "  (run them on the base and `record` first)")
            return 1
        base = {x for x in fails if scope is None or x[0] in scope}
        broken = {f for f, n in base if n == "*"}  # a file that did not load on the base hides its tests' names
        new = sorted(x for x in head if x not in base and x[0] not in broken)
        fixed = sorted(x for x in base if x not in head and x[1] != "*")
        still = sorted(x for x in head if x in base or x[0] in broken)
        print(f"NEW: {len(new)}  FIXED: {len(fixed)}  STILL: {len(still)}")
        for tag, items in (("NEW", new), ("FIXED", fixed)):
            for f, n in items:
                print(f"{tag}\t{f}\t{n}")
        return 1 if new else 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
