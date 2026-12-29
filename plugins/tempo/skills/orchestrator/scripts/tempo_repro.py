#!/usr/bin/env python3
"""The bug flow's repro guard: the reproduction test's own source hash, with the file blob as fallback.

  tempo_repro.py hash  --repo R --ref REF --file F [--name N]
      SOURCE: <sha256 hex>   or   SOURCE: NIL (<reason>)           exit 0
  tempo_repro.py check --repo R --ref REF --file F [--name N] [--source-hash H] --blob B
      PASS: compared test source <N>  |  PASS: compared file blob (<reason>)          exit 0
      FAIL: test source <N> changed (<old> -> <new>)  |  FAIL: file blob compared (fallback: <reason>) ...   exit 1
      PASS: no guard (no Test source or Test blob recorded)   when H and B are both NIL or absent; exit 0
Only the first token of H and B is compared (a `(from Commit)` mark is ignored).
How N becomes the source that is hashed:
  1. Clean N: drop backticks, a trailing `(file:line)`, and a trailing parametrize id (N ending in `]` is cut at its first `[`).
  2. Split: with `::` (pytest form) split on `::`, drop `.py` segments, split the rest on `.`, drop no module prefix. Without
     `::` split on `.` and drop the shortest leading run that ends in a segment equal to F's stem, only when a segment follows it.
  3. T = the first remaining segment (none: `names a file, not a test`; not an identifier: `is not a Python test name`).
  4. The bindings of T in module scope (def, async def, class, a Name store or del, an import alias, any star import, an
     `except`/`match` `as T`; module body and module-level if/try/with/for/while/match bodies, never a def, class or lambda body).
  5. The last binding by source position wins: a def or class directly in the module body is hashed; anything else gives
     NIL (`T is rebound at F:line`) and the blob is compared. No binding: `T not found in F`.
Not seen: `globals()[...]`, `setattr` on the module and `global T` in a function.

The source hash is the sha256 of ast.get_source_segment (from the first decorator line) of the module-level def or class named N (a
`Class.method` name resolves to the class), read from `git show REF:F`. It is compared when H is given
and not NIL and the test can be located at REF; otherwise `git rev-parse REF:F` is compared with B.
A class that only gained new tests or helpers passes too (`PASS: ... only additions`): the class in blob B is the one H records,
each of its members and its head are still there unchanged and in order, and no new one is a setup, a fixture or a name the
class or unittest already uses. A class with a base that is not unittest's own may gain only `test...` methods: another name may
override a helper of that base.
Standard library only; a bad file prints the reason and never raises.
"""
import argparse
import ast
import hashlib
import os
import re
import subprocess
import sys
import unittest

HOOKS = re.compile(r"__\w+__$|(async)?(setup|teardown)", re.I)


def git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True)
    return p.returncode, p.stdout.decode("utf-8", errors="replace").strip(), p.stdout


def test_path(name, file):
    """(parts, reason): the dotted path a Test name gives (rule steps 1 and 2 in the docstring), or
    ([], reason) when it names no test."""
    n = (name or "").replace("`", "").strip()
    n = re.sub(r"\s*\([^()]*:\d+\)\s*$", "", n).strip()
    if n.endswith("]"):
        n = n.split("[", 1)[0].strip()
    if not n:
        return [], "no test name given"
    pytest_form = "::" in n
    parts = []
    for seg in (n.split("::") if pytest_form else [n]):
        seg = seg.strip()
        if seg and not seg.endswith(".py"):
            parts += [p for p in seg.split(".") if p]
    if not pytest_form:
        stem = os.path.splitext(os.path.basename(file))[0]
        if stem in parts and parts.index(stem) < len(parts) - 1:
            parts = parts[parts.index(stem) + 1:]
    if not parts:
        return [], f"{n} names a file, not a test"
    return parts, None


class Bindings(ast.NodeVisitor):
    """Every module-scope statement that binds or unbinds `want`: (line, col, node, direct)."""

    def __init__(self, want, body):
        self.want, self.direct, self.found = want, {id(n) for n in body}, []

    def add(self, node, line=None, col=None):
        self.found.append((line or node.lineno, node.col_offset if col is None else col, node, id(node) in self.direct))

    def visit_FunctionDef(self, node):
        if node.name == self.want:
            self.add(node)

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def visit_Lambda(self, node):
        pass

    def comp(self, node):
        for n in ast.walk(node):  # a walrus in a comprehension binds in the module; its targets do not
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name) and n.target.id == self.want:
                self.add(n.target)

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = comp

    def visit_Name(self, node):
        if node.id == self.want and isinstance(node.ctx, (ast.Store, ast.Del)):
            self.add(node)

    def visit_Import(self, node):
        for al in node.names:
            if (al.asname or al.name.split(".")[0]) == self.want:
                self.add(node)

    def visit_ImportFrom(self, node):
        for al in node.names:
            if al.name == "*" or (al.asname or al.name) == self.want:
                self.add(node)

    def visit_ExceptHandler(self, node):
        if node.name == self.want:
            self.add(node)
        self.generic_visit(node)

    def visit_MatchAs(self, node):
        if node.name == self.want:
            self.add(node)
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node):
        if node.rest == self.want:
            self.add(node)
        self.generic_visit(node)


def source_hash(repo, ref, file, name):
    """(hash, None) or (None, reason)."""
    seg, _, why = located(repo, f"{ref}:{file}", file, name)
    return (None, why) if why else (hashlib.sha256(seg.encode("utf-8")).hexdigest(), None)


def located(repo, obj, file, name):
    """(source, AST node, None) of the def or class a Test name gives in the git object `obj`, or (None, None, reason)."""
    if not file.endswith(".py"):
        return None, None, "not a Python file"
    parts, why = test_path(name, file)
    if why:
        return None, None, why
    want = parts[0]
    if not want.isidentifier():
        return None, None, f"{(name or '').strip()} is not a Python test name"
    code, _, raw = git(repo, "show", obj)
    if code != 0:
        return None, None, f"{file} not found at {obj.split(':')[0]}"
    try:
        text = raw.decode("utf-8")
        tree = ast.parse(text)
    except (UnicodeDecodeError, SyntaxError, ValueError, RecursionError) as e:
        return None, None, f"{file} does not parse ({type(e).__name__})"
    b = Bindings(want, tree.body)
    for stmt in tree.body:
        b.visit(stmt)
    if not b.found:
        return None, None, f"{want} not found in {file}"
    line, _, node, direct = max(b.found, key=lambda f: (f[0], f[1]))
    if not (direct and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))):
        return None, None, f"{want} is rebound at {file}:{line}"
    seg = ast.get_source_segment(text, node)
    if seg is None:
        return None, None, f"{want} not found in {file}"
    if node.decorator_list:  # a decorator (skip, expectedFailure, parametrize) changes the test
        first = min(d.lineno for d in node.decorator_list)
        seg = "\n".join(text.splitlines()[first - 1:node.lineno - 1]) + "\n" + seg
    return seg, node, None


def plain_class(cls, repo, obj):
    """Whether a class has no base but unittest's own, so that no name added to it overrides one of a base."""
    try:
        tree = ast.parse(git(repo, "show", obj)[2])
    except (SyntaxError, ValueError, RecursionError):
        return False
    known = {al.asname or al.name for x in tree.body if isinstance(x, ast.ImportFrom) and x.module == "unittest" for al in x.names}
    return all(isinstance(b, ast.Name) and b.id in known | {"object"} or isinstance(b, ast.Attribute) and isinstance(b.value, ast.Name) and b.value.id == "unittest"
               for b in cls.bases)


def only_additions(repo, ref, file, name, blob, recorded):
    """True when the class of the reproduction test only gained new tests and helpers since the recorded source."""
    old_seg, old, _ = located(repo, blob, file, name)
    seg, new, _ = located(repo, f"{ref}:{file}", file, name)
    if not (old_seg and seg and isinstance(old, ast.ClassDef) and isinstance(new, ast.ClassDef)):
        return False
    if hashlib.sha256(old_seg.encode("utf-8")).hexdigest() != recorded:
        return False
    head = lambda c: [ast.dump(x) for x in (*c.decorator_list, *c.bases, *c.keywords)]  # noqa: E731
    left = [ast.dump(x) for x in old.body]
    added = []
    for x in new.body:
        if left and ast.dump(x) == left[0]:
            left.pop(0)
        else:
            added.append(x)
    used = {n.attr for n in ast.walk(old) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(old) if isinstance(n, ast.Name)}
    used |= {n.value for n in ast.walk(old) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    used |= {x.name for x in old.body if hasattr(x, "name")}

    plain = plain_class(new, repo, f"{ref}:{file}")

    def harmless(x):
        return (isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) and x.name not in used and (plain or x.name.startswith("test")) and not HOOKS.match(x.name)
                and not hasattr(unittest.IsolatedAsyncioTestCase, x.name)
                and not any("fixture" in ast.dump(d) for d in x.decorator_list))
    return head(old) == head(new) and not left and all(map(harmless, added))


def first_token(value):
    """The hash without a trailing mark such as `(from Commit)` or `(a script)`."""
    return (value or "").split()[0:1]


def cmd_hash(a):
    h, why = source_hash(a.repo, a.ref, a.file, a.name)
    print(f"SOURCE: {h}" if h else f"SOURCE: NIL ({why})")
    return 0


def cmd_check(a):
    recorded = (first_token(a.source_hash) or [""])[0]
    blob_in = (first_token(a.blob) or [""])[0]
    nil = lambda v: not v or v.upper().startswith("NIL")
    if nil(recorded) and nil(blob_in):
        print("PASS: no guard (no Test source or Test blob recorded)")
        return 0
    if not nil(recorded):
        new, why = source_hash(a.repo, a.ref, a.file, a.name)
        if new:
            if new == recorded:
                print(f"PASS: compared test source {a.name}")
                return 0
            if not nil(blob_in) and only_additions(a.repo, a.ref, a.file, a.name, blob_in, recorded):
                print(f"PASS: compared test source {a.name}, only additions")
                return 0
            print(f"FAIL: test source {a.name} changed ({recorded} -> {new})")
            return 1
    else:
        why = "no test source hash recorded"
    code, blob, _ = git(a.repo, "rev-parse", f"{a.ref}:{a.file}")
    if code != 0:
        print(f"FAIL: file blob compared (fallback: {why}): {a.file} not found at {a.ref}")
        return 1
    if blob == blob_in:
        print(f"PASS: compared file blob ({why})")
        return 0
    print(f"FAIL: file blob compared (fallback: {why}): {a.file} changed ({blob_in} -> {blob})")
    return 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n, fn in (("hash", cmd_hash), ("check", cmd_check)):
        p = sub.add_parser(n)
        p.add_argument("--repo", required=True)
        p.add_argument("--ref", required=True)
        p.add_argument("--file", required=True)
        p.add_argument("--name")
        if n == "check":
            p.add_argument("--source-hash")
            p.add_argument("--blob", required=True)
        p.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
