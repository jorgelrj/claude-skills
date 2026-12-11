#!/usr/bin/env python3
"""TEMPO docs: check the project's docs against the code, number and index ADRs, stamp the docs index.

Standard library only, plus git. It never commits and never edits a doc's prose: only `adr index`
(the table between the index markers) and `stamp` (index.md's last line) write files.

Usage: tempo_docs.py <command> [--repo R] [--home H] [--adr A] [args]
  --repo R  the repo (default: the working directory). --home H the docs home, repo-relative (default docs).
  --adr A   the ADR folder, repo-relative (default <home>/adr). An absolute --home or --adr inside R is
            made relative; one outside R is exit 2.

  status [--format text|json] [--docs-file F]
      HOME: <abs> EXISTS|MISSING
      INDEX: <abs> MARKED|UNMARKED|MISSING          MARKED: index.md holds the stamp line
      STAMP: <sha12> <date> | STAMP: NONE
      STAMP: <sha12> <date> UNKNOWN, using <sha12>|ROOT
                                                    the stamp commit is not in history: UNCOVERED counts
                                                    from the last commit before <date> (ROOT: none, every
                                                    file counts)
      ADR: <abs> <count> NEXT <number> | ADR: <abs> MISSING NEXT 0001
      NEW <doc>                                     a doc with no commit yet: not judged for STALE
      STALE <doc> <- <path>[, <path> ...] (<n> commits)
                                                    paths the doc cites that n commits changed after the
                                                    doc's own last commit
      GONE <doc> <- <path>                          a cited path git tracked at the doc's last commit and
                                                    does not track at HEAD
      UNCOVERED <dir>                               only with a STAMP: a source folder (depth 2 at most)
                                                    changed since the stamp that no doc cites; 20 at most,
                                                    then UNCOVERED ... <n> more
      ADR-DUP <number> <file> <file> [...]          two ADR files share a number
      BROKEN <doc>:<line> <target>                  a relative markdown link that does not resolve
      DOCS: OK | DOCS: STALE <n> | DOCS: MISSING    n counts STALE, GONE, ADR-DUP and BROKEN lines;
                                                    MISSING: no docs home
      The docs are every *.md under the home and the ADR folder (gitignored files and build or package
      folders left out), plus each file listed in F (docs.txt, one path per line) that lies in the repo.
      A doc cites a path with backticks (`src/api/`, `src/a.ts:12:5`, `app/[id]/page.tsx`) or a markdown
      link (resolved from the doc's folder, %-decoded). Paths inside the home, the ADR folder or the doc
      list are not citations. A doc is judged by its last commit: an edit not yet committed still shows
      STALE. An ADR is never judged STALE or GONE (it is never edited); its citations count for UNCOVERED
      and its links are checked. --format json prints the same data as one object (stamp.found false and
      stamp.base for UNKNOWN).
  adr next --title T [--title T ...]
      ADR: <repo-relative path> NUMBER <NNNN>       one line per title, consecutive numbers; creates nothing.
                                                    Width: the existing files' width, else 4 digits.
                                                    A date-named folder (YYYY-MM-DD-title.md files): today's
                                                    date in place of the number, and no ADR-DUP
  adr list
      <NNNN> <status> <title> <file>                one line per ADR, in number order; then ADR-LIST: <n>
  adr index [--check]
      ADR-INDEX: <abs> <count>                      rewrites the table between <!-- tempo-docs:adr-index -->
                                                    and <!-- /tempo-docs:adr-index --> in <adr>/index.md,
                                                    creating the file (and folder) when missing
      ADR-INDEX: <abs> <count> CURRENT|OUTDATED|FOREIGN
                                                    --check: writes nothing; OUTDATED when the file is
                                                    missing or its table differs from the ADR files;
                                                    FOREIGN when it exists without the index markers
                                                    (a hand-kept index: do not run adr index on it)
  stamp and adr index keep the file's newline style (LF or CRLF).
  stamp [--sha S]
      STAMP: <sha12> <date>                         writes or replaces index.md's last line
                                                    <!-- tempo-docs: refreshed <sha12> <YYYY-MM-DD> -->
                                                    (S default HEAD, today's date). index.md missing: exit 2
  links [--docs-file F]
      BROKEN <doc>:<line> <target> ...  then  LINKS: OK | LINKS: BROKEN <n>

Exit 0 ok (findings included), 2 usage or IO error (an `ERROR: <reason>` line on stderr).
"""
import argparse
import datetime
import json
import os
import posixpath
import re
import subprocess
import sys
import unicodedata
from urllib.parse import unquote
from collections import Counter
from pathlib import Path

MARKER_RE = re.compile(r"<!--\s*tempo-docs:\s*refreshed\s+([0-9a-fA-F]{7,40})\s+(\d{4}-\d{2}-\d{2})\s*-->")
IDX_OPEN = "<!-- tempo-docs:adr-index -->"
IDX_CLOSE = "<!-- /tempo-docs:adr-index -->"
ADR_NUM_RE = re.compile(r"^(\d{1,5})-.+\.md$")
ADR_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-.+\.md$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
TICK_RE = re.compile(r"`([^`\n]+)`")
LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|((?:[^()\s<>]|\([^()\s]*\))+))"
                     r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?\s*\)")
LINE_SUFFIX_RE = re.compile(r"(?::L?\d+(?::\d+)?(?:-L?\d+(?::\d+)?)?|#L\d+(?:-L\d+)?)$")
SKIP_DIRS = {".tempo", ".git", "node_modules", "build", "dist", "out", "target", "vendor", ".dart_tool",
             ".gradle", ".idea", ".vscode", "__pycache__", ".venv", "venv", "coverage", ".next", ".nuxt",
             "Pods", ".pytest_cache", ".mypy_cache", "bin", "obj", "tmp"}
DOC_SKIP_DIRS = {".git", ".tempo", "node_modules", "build", "dist", "target", ".dart_tool", ".idea", ".gradle",
                 ".venv", "venv", "__pycache__"}  # same set as tempo_config.py DOC_SKIP_DIRS
UNCOVERED_CAP = 20
DEFAULT_WIDTH = 4


class Fail(Exception):
    pass


def git(repo, *args):
    """stdout of a git call in `repo`, or None when it fails."""
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else None


def rel(repo, p):
    return Path(os.path.relpath(Path(p).resolve(), repo)).as_posix()


def inside(child, parent):
    return child == parent or child.startswith(parent + "/")


class Ctx:
    def __init__(self, a):
        self.repo = Path(a.repo or os.getcwd()).resolve()
        if not self.repo.is_dir():
            raise Fail(f"repo {self.repo} is not a folder")
        self.home = self.inner("--home", a.home or "docs")
        self.adr = self.inner("--adr", a.adr) if a.adr else self.home / "adr"
        self.index = self.home / "index.md"

    def inner(self, flag, value):
        """A path inside the repo: repo-relative, or absolute inside --repo."""
        p = Path(value)
        p = (p if p.is_absolute() else self.repo / p).resolve()
        if not inside(p.as_posix(), self.repo.as_posix()):
            raise Fail(f"{flag} {value} is outside the repo {self.repo}; pass it repo-relative")
        return p


def read_nl(path):
    """(text with \\n newlines, the file's newline)."""
    raw = path.read_bytes().decode("utf-8", errors="replace")
    return raw.replace("\r\n", "\n"), "\r\n" if "\r\n" in raw else "\n"


def write_nl(path, text, nl):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace("\n", nl))


# ---------- ADRs ----------

def adr_files(ctx):
    """(dated, [(number int, label str, path)]): numbered files by number then name, then date-named files
    (YYYY-MM-DD-title.md, label the date) by name. dated: the folder is date-named (more dated than numbered
    files): no numbering and no ADR-DUP."""
    if not ctx.adr.is_dir():
        return False, []
    nums, dates = [], []
    for p in ctx.adr.iterdir():
        if not p.is_file():
            continue
        m = ADR_DATE_RE.match(p.name)
        if m:
            dates.append((0, m.group(1), p))
        elif ADR_NUM_RE.match(p.name):
            d = ADR_NUM_RE.match(p.name).group(1)
            nums.append((int(d), d, p))
    nums.sort(key=lambda t: (t[0], t[2].name))
    dates.sort(key=lambda t: t[2].name)
    return len(dates) > len(nums), nums + dates


def adr_numbered(files):
    return [f for f in files if not ADR_DATE_RE.match(f[2].name)]


def adr_width(files):
    files = adr_numbered(files)
    if not files:
        return DEFAULT_WIDTH
    counts = Counter(len(d) for _, d, _ in files)
    top = max(counts.values())
    return max(w for w, c in counts.items() if c == top)


def adr_next(dated, files):
    """Next ADR label: today's date in a date-named folder, else the next number."""
    if dated:
        return datetime.date.today().isoformat()
    nums = adr_numbered(files)
    return str((max(n for n, _, _ in nums) + 1) if nums else 1).zfill(adr_width(files))


def slug(title):
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60].strip("-")
    return s or "decision"


def adr_meta(path):
    """(title, status) from an ADR file; tolerates other ADR formats."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return path.stem, "UNKNOWN"
    title, status = None, None
    for i, line in enumerate(lines):
        s = line.strip()
        if title is None and s.startswith("# "):
            title = re.sub(r"^#\s+(?:ADR[-\s]?\d+\s*[:.\-]\s*)?", "", s).strip()
        if status is None:
            m = re.match(r"^\**\s*Status\s*\**\s*:\s*\**\s*(.+)$", s, re.I)
            if m:
                status = re.split(r"\s+·\s+", m.group(1))[0].strip(" *")
            elif re.match(r"^#{2,}\s+Status\s*$", s, re.I):
                status = next((x.strip(" *") for x in lines[i + 1:] if x.strip()), None)
        if title and status:
            break
    return title or path.stem, status or "UNKNOWN"


def cmd_adr_next(ctx, a):
    dated, files = adr_files(ctx)
    label = adr_next(dated, files)
    for t in a.title:
        print(f"ADR: {rel(ctx.repo, ctx.adr / (label + '-' + slug(t) + '.md'))} NUMBER {label}")
        if not dated:
            label = str(int(label) + 1).zfill(len(label))


def cmd_adr_list(ctx, a):
    _, files = adr_files(ctx)
    for _, label, p in files:
        title, status = adr_meta(p)
        print(f"{label} {status} {title} {rel(ctx.repo, p)}")
    print(f"ADR-LIST: {len(files)}")


def has_markers(text):
    return IDX_OPEN in text and IDX_CLOSE in text and text.index(IDX_OPEN) < text.index(IDX_CLOSE)


def cmd_adr_index(ctx, a):
    _, files = adr_files(ctx)
    rows = ["| ADR | Title | Status |", "|---|---|---|"]
    esc = lambda s: s.replace("|", "\\|")
    for _, label, p in files:
        title, status = adr_meta(p)
        rows.append(f"| [{label}]({p.name}) | {esc(title)} | {esc(status)} |")
    block = "\n".join([IDX_OPEN, *rows, IDX_CLOSE])
    path = ctx.adr / "index.md"
    try:
        if not a.check:
            ctx.adr.mkdir(parents=True, exist_ok=True)
        text, nl = read_nl(path) if path.exists() else (
            "# Architecture decisions\n\n"
            "Generated by `tempo_docs.py adr index`. Do not edit the table by hand.\n\n", "\n")
        if has_markers(text):
            head, rest = text.split(IDX_OPEN, 1)
            tail = rest.split(IDX_CLOSE, 1)[1]
            new = head + block + tail
        else:
            new = text.rstrip("\n") + "\n\n" + block + "\n"
        if a.check:
            state = ("OUTDATED" if not path.exists() else "FOREIGN" if not has_markers(text)
                     else "CURRENT" if new == text else "OUTDATED")
            print(f"ADR-INDEX: {path} {len(files)} {state}")
            return
        if new != text or not path.exists():
            write_nl(path, new, nl)
    except OSError as e:
        raise Fail(f"cannot write {path}: {e}")
    print(f"ADR-INDEX: {path} {len(files)}")


# ---------- stamp ----------

def read_stamp(ctx):
    if not ctx.index.is_file():
        return None
    m = None
    for m in MARKER_RE.finditer(ctx.index.read_text(encoding="utf-8", errors="replace")):
        pass
    return (m.group(1)[:12].lower(), m.group(2)) if m else None


def cmd_stamp(ctx, a):
    if not ctx.index.is_file():
        raise Fail(f"{ctx.index} is missing; write index.md first")
    full = git(ctx.repo, "rev-parse", "--verify", "--quiet", f"{a.sha or 'HEAD'}^{{commit}}")
    if not full:
        raise Fail(f"{a.sha or 'HEAD'} is not a commit in {ctx.repo}")
    sha, today = full.strip()[:12], datetime.date.today().isoformat()
    text, nl = read_nl(ctx.index)
    kept = [l for l in text.split("\n") if not MARKER_RE.search(l)]
    while kept and not kept[-1].strip():
        kept.pop()
    kept += ["", f"<!-- tempo-docs: refreshed {sha} {today} -->"]
    write_nl(ctx.index, "\n".join(kept) + "\n", nl)
    print(f"STAMP: {sha} {today}")


# ---------- docs and citations ----------

def doc_set(ctx, docs_file):
    """Every *.md under the home and the ADR folder (tracked or untracked, not gitignored, no DOC_SKIP_DIRS
    folder), plus each repo file docs_file lists."""
    found = set()
    roots = [r for r in (ctx.home, ctx.adr) if r.is_dir()]
    out = git(ctx.repo, "ls-files", "-co", "--exclude-standard", "-z", "--", *(rel(ctx.repo, r) for r in roots)) \
        if roots else ""
    if out is not None:
        cands = [ctx.repo / f for f in out.split("\0") if f.endswith(".md")]
    else:  # not a git repo
        cands = [p for r in roots for p in r.rglob("*.md")]
    for p in cands:
        if p.is_file() and not DOC_SKIP_DIRS.intersection(Path(rel(ctx.repo, p)).parts[:-1]):
            found.add(p.resolve())
    if docs_file:
        try:
            lines = Path(docs_file).read_text(encoding="utf-8").splitlines()
        except OSError as e:
            raise Fail(f"cannot read {docs_file}: {e}")
        for line in lines:
            if not line.strip():
                continue
            p = Path(line.strip())
            p = (p if p.is_absolute() else ctx.repo / p).resolve()
            if p.is_file() and inside(p.as_posix(), ctx.repo.as_posix()):
                found.add(p)
    return sorted(found)


def prose_lines(text):
    """(line number, line) outside fenced code blocks."""
    fenced = False
    for i, line in enumerate(text.splitlines(), 1):
        if FENCE_RE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            yield i, line


def link_targets(line):
    """Markdown link targets on a line, inline code removed: (raw target, decoded path without #/?)."""
    out = []
    for angled, bare in LINK_RE.findall(TICK_RE.sub("", line)):
        t = angled or bare
        out.append((t, unquote(t.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")))
    return out


def is_external(t):
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", t)) or t.startswith(("#", "//"))


def clean_path(tok):
    tok = tok.strip().strip("\"'").replace("\\", "/")
    if not tok or re.search(r"\s", tok) or tok.startswith(("/", "~", "-")) or "://" in tok:
        return None
    if re.search(r"[*?<>$|]", tok):
        return None
    tok = LINE_SUFFIX_RE.sub("", tok).split("#", 1)[0]
    tok = tok[2:] if tok.startswith("./") else tok
    tok = tok.rstrip("/").rstrip(",.;:")
    if not tok or tok in (".", "..") or tok.startswith("../"):
        return None
    return posixpath.normpath(tok)


def citations(text, doc_rel):
    """Candidate repo-relative paths a doc cites: backticked (repo-relative) and markdown links."""
    out = set()
    doc_dir = posixpath.dirname(doc_rel)
    for _, line in prose_lines(text):
        for tok in TICK_RE.findall(line):
            p = clean_path(tok)
            if p:
                out.add(p)
        for raw, t in link_targets(line):
            if is_external(raw) or not t:
                continue
            p = posixpath.normpath(t.lstrip("/") if t.startswith("/") else posixpath.join(doc_dir, t))
            if p not in (".", "") and not p.startswith(".."):
                out.add(p.rstrip("/"))
    return out


def broken_links(ctx, docs):
    out = []
    for d in docs:
        text = d.read_text(encoding="utf-8", errors="replace")
        for n, line in prose_lines(text):
            for raw, target in link_targets(line):
                if is_external(raw) or not target:
                    continue
                p = (ctx.repo / target.lstrip("/")) if target.startswith("/") else (d.parent / target)
                if not p.exists():
                    out.append((rel(ctx.repo, d), n, raw))
    return out


# ---------- status ----------

def tree_paths(ctx, rev="HEAD"):
    """(files, dirs) git tracks at rev, or (None, None) when rev is not a commit."""
    out = git(ctx.repo, "ls-tree", "-r", "-z", "--name-only", rev)
    if out is None:
        return None, None
    files = {f for f in out.split("\0") if f}
    dirs = set()
    for f in files:
        parts = f.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    return files, dirs


def stamp_base(ctx, stamp):
    """(found, base): the stamp commit when git has it, else the last commit before the stamp date
    ("ROOT" when there is none: every file counts as changed)."""
    if git(ctx.repo, "cat-file", "-e", f"{stamp[0]}^{{commit}}") is not None:
        return True, stamp[0]
    b = (git(ctx.repo, "rev-list", "-1", f"--before={stamp[1]} 00:00:00", "HEAD") or "").strip()
    return False, b[:12] or "ROOT"


def commits_since(ctx, since):
    """[(sha, [files])] for since..HEAD."""
    out = git(ctx.repo, "log", "--no-renames", "--format=%x01%H", "--name-only", f"{since}..HEAD") or ""
    res = []
    for chunk in out.split("\x01")[1:]:
        lines = [l for l in chunk.splitlines() if l.strip()]
        if lines:
            res.append((lines[0], lines[1:]))
    return res


def is_doc_path(ctx, p, doc_rels):
    home, adr = rel(ctx.repo, ctx.home), rel(ctx.repo, ctx.adr)
    return p in doc_rels or inside(p, home) or inside(p, adr) or inside(p, ".tempo")


def is_adr(ctx, d):
    return d.parent == ctx.adr and (d.name == "index.md" or bool(ADR_NUM_RE.match(d.name))
                                    or bool(ADR_DATE_RE.match(d.name)))


def status(ctx, docs_file):
    files_at_head, dirs_at_head = tree_paths(ctx)
    has_head = files_at_head is not None
    docs = doc_set(ctx, docs_file)
    doc_rels = {rel(ctx.repo, d) for d in docs}
    stamp = read_stamp(ctx)
    found, base = stamp_base(ctx, stamp) if stamp and has_head else (False, None)
    dated, adrs = adr_files(ctx)
    res = {
        "home": {"path": str(ctx.home), "exists": ctx.home.is_dir()},
        "index": {"path": str(ctx.index),
                  "state": "MISSING" if not ctx.index.is_file() else ("MARKED" if stamp else "UNMARKED")},
        "stamp": {"sha": stamp[0], "date": stamp[1], "found": found, "base": base} if stamp else None,
        "adr": {"path": str(ctx.adr), "exists": ctx.adr.is_dir(), "count": len(adrs),
                "next": adr_next(dated, adrs)},
        "new": [], "stale": [], "gone": [], "uncovered": [], "uncovered_more": 0, "adr_dup": [], "broken": [],
    }
    all_cites = set()
    cache, trees = {}, {}
    for d in docs:
        drel = rel(ctx.repo, d)
        text = d.read_text(encoding="utf-8", errors="replace")
        cites = {p for p in citations(text, drel) if not is_doc_path(ctx, p, doc_rels)}
        tracked = {p for p in cites if p in files_at_head or p in dirs_at_head} if has_head else set()
        live = tracked | {p for p in cites - tracked if (ctx.repo / p).exists()}
        all_cites |= live
        if is_adr(ctx, d):  # an ADR is never edited: its citations count for UNCOVERED, it is never judged
            continue
        last = (git(ctx.repo, "log", "-1", "--format=%H", "--", drel) or "").strip() if has_head else ""
        if not last:
            res["new"].append(drel)
            continue
        if cites - tracked:
            if last not in trees:
                trees[last] = tree_paths(ctx, last)
            was_files, was_dirs = trees[last]
            res["gone"] += [{"doc": drel, "path": p} for p in sorted(cites - tracked)
                            if p in (was_files or ()) or p in (was_dirs or ())]
        if last not in cache:
            cache[last] = commits_since(ctx, last)
        hit_paths, hit_commits = set(), set()
        for sha, changed in cache[last]:
            for p in live:
                if any(inside(f, p) for f in changed):
                    hit_paths.add(p)
                    hit_commits.add(sha)
        if hit_paths:
            res["stale"].append({"doc": drel, "paths": sorted(hit_paths), "commits": len(hit_commits)})
    if base:
        if base == "ROOT":
            changed = sorted(files_at_head)
        else:
            changed = (git(ctx.repo, "diff", "--no-renames", "--name-only", "-z", base, "HEAD") or "").split("\0")
        keys = set()
        for f in filter(None, changed):
            parts = f.split("/")[:-1]
            if not parts or any(x in SKIP_DIRS for x in parts[:2]):
                continue
            key = "/".join(parts[:2])
            if is_doc_path(ctx, key, doc_rels):
                continue
            keys.add(key)
        unc = sorted(k for k in keys
                     if not any(inside(c, k) or inside(k, c) for c in all_cites))
        res["uncovered"] = unc[:UNCOVERED_CAP]
        res["uncovered_more"] = max(0, len(unc) - UNCOVERED_CAP)
    by_num = {}
    for n, digits, p in ([] if dated else adr_numbered(adrs)):
        by_num.setdefault(n, []).append((digits, rel(ctx.repo, p)))
    for n in sorted(by_num):
        if len(by_num[n]) > 1:
            res["adr_dup"].append({"number": by_num[n][0][0], "files": [f for _, f in by_num[n]]})
    res["broken"] = [{"doc": d, "line": n, "target": t} for d, n, t in broken_links(ctx, docs)]
    count = len(res["stale"]) + len(res["gone"]) + len(res["adr_dup"]) + len(res["broken"])
    res["count"] = count
    res["verdict"] = "MISSING" if not ctx.home.is_dir() else ("STALE" if count else "OK")
    return res


def print_status(res):
    h, i, a = res["home"], res["index"], res["adr"]
    print(f"HOME: {h['path']} {'EXISTS' if h['exists'] else 'MISSING'}")
    print(f"INDEX: {i['path']} {i['state']}")
    st = res["stamp"]
    if not st:
        print("STAMP: NONE")
    elif st["found"]:
        print(f"STAMP: {st['sha']} {st['date']}")
    else:
        print(f"STAMP: {st['sha']} {st['date']} UNKNOWN" + (f", using {st['base']}" if st["base"] else ""))
    print(f"ADR: {a['path']} {a['count'] if a['exists'] else 'MISSING'} NEXT {a['next']}")
    for d in res["new"]:
        print(f"NEW {d}")
    for s in res["stale"]:
        print(f"STALE {s['doc']} <- {', '.join(s['paths'])} ({s['commits']} commits)")
    for g in res["gone"]:
        print(f"GONE {g['doc']} <- {g['path']}")
    for u in res["uncovered"]:
        print(f"UNCOVERED {u}")
    if res["uncovered_more"]:
        print(f"UNCOVERED ... {res['uncovered_more']} more")
    for d in res["adr_dup"]:
        print(f"ADR-DUP {d['number']} {' '.join(d['files'])}")
    for b in res["broken"]:
        print(f"BROKEN {b['doc']}:{b['line']} {b['target']}")
    v = res["verdict"]
    print("DOCS: OK" if v == "OK" else ("DOCS: MISSING" if v == "MISSING" else f"DOCS: STALE {res['count']}"))


def cmd_status(ctx, a):
    res = status(ctx, a.docs_file)
    if a.format == "json":
        print(json.dumps(res, indent=2))
    else:
        print_status(res)


def cmd_links(ctx, a):
    broken = broken_links(ctx, doc_set(ctx, a.docs_file))
    for d, n, t in broken:
        print(f"BROKEN {d}:{n} {t}")
    print(f"LINKS: BROKEN {len(broken)}" if broken else "LINKS: OK")


# ---------- main ----------

def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo")
    common.add_argument("--home")
    common.add_argument("--adr")
    ap = argparse.ArgumentParser(prog="tempo_docs.py", description="TEMPO project docs helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", parents=[common])
    s.add_argument("--format", choices=("text", "json"), default="text")
    s.add_argument("--docs-file")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("links", parents=[common])
    s.add_argument("--docs-file")
    s.set_defaults(fn=cmd_links)
    s = sub.add_parser("stamp", parents=[common])
    s.add_argument("--sha")
    s.set_defaults(fn=cmd_stamp)
    adr = sub.add_parser("adr").add_subparsers(dest="adr_cmd", required=True)
    s = adr.add_parser("next", parents=[common])
    s.add_argument("--title", action="append", required=True)
    s.set_defaults(fn=cmd_adr_next)
    s = adr.add_parser("list", parents=[common])
    s.set_defaults(fn=cmd_adr_list)
    s = adr.add_parser("index", parents=[common])
    s.add_argument("--check", action="store_true")
    s.set_defaults(fn=cmd_adr_index)
    a = ap.parse_args(argv)
    try:
        a.fn(Ctx(a), a)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
