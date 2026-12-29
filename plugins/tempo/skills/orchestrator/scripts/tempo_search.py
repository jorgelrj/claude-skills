#!/usr/bin/env python3
"""TEMPO search: the files a Task Card's words lead to, written as the Context Map before the architect plans.

  tempo_search.py <task dir> --repo R (--ref COMMIT | --tree DIR) [--out context.md]

It takes terms from `task.md`: §4 Target and Anchor (the target), §2 Terms, and every path, symbol, route or text in
backticks or quotes in §1, §2, §4 and §5. It looks them up in the commit with `git grep` and `git ls-tree`, never in the checkout's branch.
  --ref   the base commit to read
  --tree  a worktree at the base commit (its HEAD is read), instead of --ref
  --out   the file to write, in the task folder (default context.md)
The file has the layout of the template `context.md`: the files that define or use each term, ranked, with a line and
why; their tests, by name and by import (tempo_affected.py); what imports them; the closest files beside them; the docs
that name the terms; the last commits on the top files. A section it cannot fill is NIL. It is a search, not a reading:
no file is marked CHANGE.
Prints
  SEARCH: OK | <n> files, <n> tests, <n> importers | <file>    exit 0
  SEARCH: THIN | <the target's terms>                          exit 3: nothing in the commit matches the target; the
                                                               file holds what the other terms gave
Exit 2 on a usage or git error. Standard library only, plus git.
"""
import argparse
import difflib
import math
import posixpath
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tempo_affected as ta  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

FILES, TESTS, IMPORTERS, DOCS, SIBLINGS, COMMITS = 25, 15, 10, 8, 5, 6  # lines per list
TERMS = 16  # terms looked up
COMMON = 150  # a term in more files than this leads nowhere: only its definitions and paths count
HITS, EACH, SECONDS = 60_000, 3_000, 25  # lines one git grep may print, for all terms and for one alone; seconds per call
READ = 500  # files read to find importers
SKIP = ["*.lock", "*-lock.json", "*-lock.yaml", "*.min.js", "*.map", "*.snap", "*.svg", "*.g.dart", "*.freezed.dart",
        "*/generated/*", "generated/*", "*/node_modules/*", "node_modules/*", "*/vendor/*", "vendor/*", "*/dist/*", "dist/*"]
STOP = set("""a an and any are as at be by can do does for from has have in into is it its new nil no not now of on or our same
shall should so that the their them then there these they this to use used user users want when where which while who will with
without add added adds change changed changes make makes show shows present asked answered explore find status only also app
page screen button field value file code feature request""".split())
DOC = re.compile(r"\.(?:md|mdx|rst|adoc)$", re.I)
SCHEMA = re.compile(r"(?:^|/)(?:migrations?|schemas?|models?|entities)/|\.(?:sql|prisma|proto|graphql)$", re.I)
PATHLIKE = re.compile(r"(?:[\w@.()\[\]-]+/)+[\w@.()\[\]-]*|[\w-]{2,}(?:\.[\w-]+)*\.[A-Za-z]\w{0,7}")
ROUTE = re.compile(r"(?<![\w./:])/[\w:{}-]+(?:/[\w:{}.-]+)*")
SYMBOL = re.compile(r"\b(?:[a-z]+[a-z0-9]*[A-Z]\w*|[A-Z]\w*[a-z]\w*[A-Z]\w*|[A-Za-z]\w*_\w+)\b")
QUOTED = re.compile(r"`([^`\n]+)`|\"([^\"\n]{2,80})\"|\u201c([^\u201d\n]{2,80})\u201d|(?<!\w)'([^'\n]{2,80})'(?!\w)")
DEFINES = (r"(?:\b(?:def|class|function|func|fun|fn|interface|type|enum|struct|trait|protocol|extension|mixin|module|record|object|"
           r"const|let|var|val|final|static|sub|resource)\b[^=;(]{{0,60}}?(?<![\w.]){t}(?!\w)"
           r"|\bcreate\s+(?:table|view|index|type)\b[^(]{{0,60}}(?<!\w){t}(?!\w)"
           r"|^\s*[\"']?{t}[\"']?\s*(?::|=(?!=))"
           r"|^\s*(?!(?:return|await|new|else|throw|yield|case)\b)(?:[\w<>\[\],?.]+\s+)+{t}\s*\([^;]*$)")


class Term:
    """A word of the card: `kind` path, exact (a symbol, route or quoted text) or phrase (plain words, in any case style)."""

    def __init__(self, text, kind, target):
        self.text, self.kind, self.target = text, kind, target
        words = [re.escape(w) for w in re.findall(r"\w+", text)]
        self.rx = re.compile(r"[-_ ]?".join(words), re.I) if kind == "phrase" else re.compile(
            (r"(?<!\w)" if text[0].isalnum() or text[0] == "_" else "") + re.escape(text) + (r"(?!\w)" if text[-1].isalnum() or text[-1] == "_" else ""))
        self.defines = re.compile(DEFINES.format(t=(r"[-_ ]?".join(words) if kind == "phrase" else re.escape(text))), re.I)
        self.files = {}  # path: [(line number, text, defines)]
        self.there = kind != "path"  # a path: whether the commit holds it. A line that has only its file name is a hint


def section(text, number):
    m = re.search(rf"(?ms)^## {number} [^\n]*\n(.*?)(?=^## |\Z)", text)
    return m.group(1) if m else ""


def words_of(text):
    """The phrases of plain words: runs without a stop word, of at most three words."""
    out = []
    for part in re.split(r"[^\w\s-]+", re.sub(QUOTED, " . ", text)):
        run = []
        for w in [*re.findall(r"[A-Za-z][\w-]*", part), ""]:
            if w and w.lower() not in STOP and len(w) > 2:
                run.append(w)
                continue
            out += [" ".join(run)] if 1 < len(run) <= 3 else [" ".join(p) for p in zip(run, run[1:])]
            run = []
    return out


def terms_of(card):
    """The card's terms, the target's first."""
    out = {}

    def add(text, target, kind=None):
        text = text.strip().rstrip(".,;:")
        text = re.sub(r":\d+(?:-\d+)?$", "", text)  # a path with its line
        if len(text) < 3 or text.upper() in ("NIL", "PRESENT", "ANSWERED") or "\n" in text or text.lower() in STOP:
            return
        if not kind:
            kind = "path" if PATHLIKE.fullmatch(text) and not text.startswith("/") else "exact"
            text = re.sub(r"\(.*\)$", "", text) or text if kind == "exact" else text  # `save()` is the symbol save
        key = text.lower() if kind == "phrase" else text
        if key not in out:
            out[key] = Term(text, kind, target)
        out[key].target |= target

    def scan(text, target, plain=False):
        for m in QUOTED.finditer(text):
            add(next(g for g in m.groups() if g), target)
        rest = QUOTED.sub(" ", text)
        for rx in (PATHLIKE, ROUTE, SYMBOL):
            for m in rx.finditer(rest):
                if rx is not PATHLIKE or "." in m.group(0) or m.group(0).count("/") > 1:  # `and/or` is no path
                    add(m.group(0), target)
        if plain:
            for p in words_of(PATHLIKE.sub(" . ", rest)):
                add(p, target, "phrase")

    fourth, second = section(card, 4), section(card, 2)
    aim = " \n".join(re.sub(r"(?i)\bstatus:.*", "", m) for m in re.findall(r"(?m)^\s*- (?:Target|Anchor):(.*)$", fourth))
    aim = re.sub(r"EXPLORE WILL FIND|\bNIL\b", "", aim)
    scan(aim, True, plain=True)
    if not out:  # one plain word (the export button): better than nothing
        for w in re.findall(r"[A-Za-z][\w-]{3,}", aim):
            add(w, True, None if w.lower() in STOP else "phrase")
    for line in second.splitlines():
        m = re.match(r"\s*- ([^:\n]{2,60}):(.*)", line)
        if m:
            name = m.group(1).strip("`\"* ")
            mine = bool(name) and re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", aim) is not None
            if " " in name:
                add(name, mine, "phrase")
            elif name.lower() not in STOP:
                add(name, mine)
            scan(m.group(2), mine)
    for text in (fourth, section(card, 1), section(card, 5)):
        scan(text, False)
    found = sorted(out.values(), key=lambda t: not t.target)
    return found[:TERMS]


def grep(repo, ref, terms, flags, most=None, seconds=SECONDS):
    """([(path, line number, text)] of the lines of ref that hold one of terms, whether it was cut at `most` or `seconds`)."""
    if not terms:
        return [], False
    cmd = ["git", "-C", str(repo), "-c", "core.quotePath=false", "grep", "-n", "-z", "-I", "--full-name", "--no-color", *flags]
    for t in terms:
        cmd += ["-e", t]
    proc = subprocess.Popen([*cmd, ref, "--", ":(top)", *[f":(top,exclude){g}" for g in SKIP]], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    late = threading.Timer(seconds, proc.kill)
    late.start()
    out, cut = [], False
    try:
        for raw in proc.stdout:
            parts = raw.decode("utf-8", "replace").rstrip("\r\n").split("\0", 2)
            if len(parts) == 3 and parts[1].isdigit():
                out.append((parts[0][len(ref) + 1:], int(parts[1]), parts[2][:400]))
            if len(out) >= (most or HITS):
                cut = True
                break
    finally:
        cut = cut or not late.is_alive()
        late.cancel()
        proc.kill()
        proc.stdout.close()
        code = proc.wait()
    if code not in (0, 1) and not cut:
        raise ta.Fail(f"git grep ended with {code}")
    return out, cut


def look_up(repo, ref, terms, files):
    """Fill each term's files. True when a search was cut short."""
    cut = False
    for t in terms:
        if t.kind == "path":
            want = t.text.lstrip("./").rstrip("/")
            hits = [f for f in files if f == want] or [f for f in files if f.endswith("/" + want)]
            if not hits and t.text.endswith("/"):
                hits = [f for f in files if f.startswith(want + "/")]
            for f in hits[:FILES]:
                t.files[f] = [(1, "", True)]
            t.there = bool(hits)
    exact, phrase = [t for t in terms if t.kind != "phrase"], [t for t in terms if t.kind == "phrase"]
    plain = lambda t: posixpath.basename(t.text.rstrip("/")) if t.kind == "path" else t.text
    wide = ["[-_ ]?".join(re.findall(r"\w+", t.text)) for t in phrase]
    for group, words, flags in ((exact, [plain(t) for t in exact], ["-F"]), (phrase, wide, ["-i", "-E"])):
        lines, short = grep(repo, ref, words, flags)
        if short and len(words) > 1:  # one common word must not hide the others: each on its own, within the same time
            until, lines = time.monotonic() + SECONDS, []
            for w in dict.fromkeys(words):
                lines += grep(repo, ref, [w], flags, EACH, max(1, until - time.monotonic()))[0]
            lines = list(dict.fromkeys(lines))
        cut |= short
        for path, n, text in lines:
            for t in group:
                rx = t.rx if t.kind != "path" else re.compile(re.escape(plain(t)))
                if rx.search(text):
                    t.files.setdefault(path, []).append((n, text, t.kind != "path" and bool(t.defines.search(text))))
    squash = lambda s: re.sub(r"[\W_]", "", s).lower()
    for t in terms:
        if t.kind != "path" and len(squash(t.text)) > 3:
            for f in files:
                if squash(posixpath.basename(f).split(".")[0]) == squash(t.text) and not skipped(f):
                    t.files.setdefault(f, []).insert(0, (1, "", True))
    return cut


def skipped(path):
    return any(ta.fnmatch_path(path, g) for g in SKIP)


def rank(terms, globs=None):
    """({path: (score, line, why)} of code, of tests, of docs)."""
    code, tests, docs = {}, {}, {}
    for t in terms:
        many = len(t.files) > COMMON
        rare = 1 + math.log10(max(1, sum(any(h[2] for h in hits) for hits in t.files.values())))  # defined everywhere: says little
        for path, hits in t.files.items():
            defined = next((h for h in hits if h[2]), None)
            if many and not defined:
                continue
            named = bool(defined) and not defined[1]
            n = (defined or hits[0])[0]
            score = (60 if named else 50 if defined else 0) + 4 * min(len(hits), 5) + 10
            score *= (2 if t.target else 1) / rare
            hint = t.kind == "path" and not defined and not any(t.text in h[1] for h in hits)
            why = f"names `{posixpath.basename(t.text.rstrip('/'))}`" if hint else f"{'is' if named else 'defines' if defined else 'uses'} `{t.text}`"
            kind = docs if DOC.search(path) else tests if ta.is_test(path, globs) else code
            old = kind.get(path)
            kind[path] = (score + old[0], old[1] if old[3] >= score else n, [*old[2], why], max(old[3], score)) if old else (score, n, [why], score)
    order = lambda d: dict(sorted(d.items(), key=lambda kv: (-kv[1][0], kv[0])))
    return order(code), order(tests), order(docs)


def siblings(path, files):
    """The files beside path with its extension, the most alike by name first."""
    folder, name = posixpath.split(path)
    ext = name[name.index("."):] if "." in name[1:] else ""
    near = [f for f in files if posixpath.dirname(f) == folder and f != path and ext and f.endswith(ext) and not ta.is_test(f)
            and posixpath.basename(ta.noext(f)) not in ta.INDEXES]
    alike = lambda f: difflib.SequenceMatcher(None, posixpath.basename(f), name).ratio()
    return sorted(near, key=lambda f: (-alike(f), f))[:SIBLINGS]


def commits(repo, ref, paths):
    if not paths:
        return []
    try:
        r = subprocess.run(["git", "-C", str(repo), "log", f"-n{COMMITS}", "--date=short", "--format=%h%x09%ad%x09%s", ref, "--",
                            *[f":(top,literal){p}" for p in paths]], capture_output=True, timeout=SECONDS)
    except subprocess.TimeoutExpired:
        return []
    return [x.split("\t", 2) for x in r.stdout.decode("utf-8", "replace").splitlines() if x.count("\t") >= 2]


def search(repo, ref, card):
    ref = ta.git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    files, terms = ta.files_at(repo, ref), terms_of(card)
    cut = look_up(repo, ref, terms, files)
    code, tests, docs = rank(terms)
    top = list(code)[:FILES]
    first = [p for p in top if any("defines" in w or w.startswith("is ") for w in code[p][2])][:6] or top[:3]
    packages = ta.packages_in(files)
    named, sources = {}, {}
    for f in files:
        kind = named if ta.is_test(f) else sources
        kind.setdefault(ta.package_of(f, packages), {}).setdefault(f.rpartition("/")[2].split(".")[0], []).append(f)
    why_test = {}
    for p in top[:8]:
        for t in ta.by_name(p, named, sources, packages):
            why_test.setdefault(t, f"named after `{p}`")
    users = {}
    for p, found in (ta.importers(repo, ref, first, files, packages, ["*"], most=READ) if first else {}).items():
        for f in sorted(found):
            if ta.is_test(f):
                why_test.setdefault(f, f"imports `{p}`")
            elif f not in top and not skipped(f):
                users.setdefault(f, f"imports `{p}`")
    for t, (_, _, why, _) in tests.items():
        why_test.setdefault(t, "; ".join(why[:2]))
    aimed = [t for t in terms if t.target]  # a doc that only mentions the target is no place to start
    return {"ref": ref, "terms": terms, "cut": cut, "code": {p: code[p] for p in top}, "left": len(code) - len(top), "first": first,
            "tests": why_test, "importers": users, "docs": docs, "siblings": {p: s for p in first[:2] if (s := siblings(p, files))},
            "commits": commits(repo, ref, first[:3] or top[:3]),
            "found": any(t.there and (t.kind == "path" or not DOC.search(f)) for t in (aimed or terms) for f in t.files), "aimed": aimed or terms}


def render(task_id, card, r):
    lane = re.search(r"(?m)^- Size:\s*([SML])\b", card)
    outcome = re.search(r"(?m)^- Outcome:\s*(.*?)(?:\s*Status:.*)?$", card)
    cut = lambda d, n: list(d.items())[:n]
    L = [f"# Context Map: {task_id}", f"Lane: {lane.group(1) if lane else 'M'} · Issued by: tempo_search.py, at {r['ref'][:12]}", "",
         "## 1 Objective", outcome.group(1).strip() if outcome and outcome.group(1).strip() else "See task.md §4 Outcome.",
         "This is a search by the Task Card's words, not a reading: no file below was judged. Open what you need.", "", "## 2 Files"]
    body = [f"- `{p}:{n}` | READ | {'; '.join(why[:4])}" for p, (_, n, why, _) in r["code"].items()]
    body += [f"- ({r['left']} more files name a term)"] if r["left"] > 0 else []
    body += [f"- `{t}` | TEST | {why}" for t, why in cut(r["tests"], TESTS)]
    body += [f"- `{p}` | READ | {why}" for p, why in cut(r["importers"], IMPORTERS)]
    body += [f"- `{p}:{n}` | READ | doc: {'; '.join(why[:3])}" for p, (_, n, why, _) in cut(r["docs"], DOCS)]
    L += body or ["NIL"]
    data = [f"- `{p}:{n}`: {'; '.join(why[:3])}" for p, (_, n, why, _) in r["code"].items() if SCHEMA.search(p)]
    L += ["", "## 3 Data model", *(data or ["NIL"]), "", "## 4 Patterns to follow"]
    L += [f"- Beside `{p}`: {', '.join(f'`{s}`' for s in near)}. Use the closest one as the pattern when it does the same kind of work."
          for p, near in r["siblings"].items()] or ["NIL"]
    L += ["", "## 5 Tests", "- Test command: the `test_one` line of your prompt",
          f"- Existing tests for this area: {', '.join(f'`{t}`' for t, _ in cut(r['tests'], TESTS)) or 'NIL'}",
          "- Build or typecheck command: the `typecheck` line of your prompt", "", "## 6 Risks"]
    L += [f"- Changed lately in the top files: {h} {at} {what}" for h, at, what in r["commits"]] or ["NIL"]
    L += ["", "## 7 Open questions"]
    ask = [f"- Nothing in the commit matches `{t.text}`" for t in r["terms"] if not t.files or not t.there]
    ask += [f"- `{t.text}` is in {len(t.files)} files: only those that define it are listed" for t in r["terms"] if len(t.files) > COMMON]
    ask += ["- The search was cut short: some files that name a term are missing here"] if r["cut"] else []
    L += ask or ["NIL"]
    L += ["", "## 8 Consumed behaviour", "NIL", "", "## 9 Docs that disagree with the code", "NIL"]
    return "\n".join(x.replace("{{", "{ {").replace("}}", "} }") for x in L) + "\n"  # `{{` is a template's hole


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--repo", required=True)
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--ref")
    where.add_argument("--tree")
    p.add_argument("--out", default="context.md")
    a = p.parse_args(argv)
    d = Path(a.dir).resolve()
    out = d / a.out
    try:
        card = (d / "task.md").read_text(encoding="utf-8")
        if d not in out.resolve().parents:
            raise ta.Fail(f"--out {out} is outside the task folder")
        r = search(a.tree or a.repo, "HEAD" if a.tree else a.ref, card)
        out.write_text(render(d.name, card, r), encoding="utf-8")
    except (ta.Fail, OSError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2
    if not r["found"]:
        print(f"SEARCH: THIN | {', '.join(t.text for t in r['aimed']) or 'the Task Card names no target'}")
        return 3
    print(f"SEARCH: OK | {len(r['code'])} files, {len(r['tests'])} tests, {len(r['importers'])} importers | {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
