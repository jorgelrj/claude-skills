#!/usr/bin/env python3
"""TEMPO docs: check the project's docs against the code, number and index ADRs, stamp the docs index.

Standard library only, plus git. It never commits and never edits a doc's prose: only `adr index`
(the table between the index markers) and `stamp` (index.md's last line) write files.

Usage: tempo_docs.py <command> [--repo R] [--home H] [--adr A] [args]
  --repo R  the repo (default: the working directory). --home H the docs home, repo-relative (default docs).
  --adr A   the ADR folder, repo-relative (default <home>/adr).

  status [--format text|json] [--docs-file F]
      HOME: <abs> EXISTS|MISSING
      INDEX: <abs> MARKED|UNMARKED|MISSING          MARKED: index.md holds the stamp line
      STAMP: <sha12> <date> | STAMP: NONE
      ADR: <abs> <count> NEXT <number> | ADR: <abs> MISSING NEXT 0001
      NEW <doc>                                     a doc with no commit yet: not judged for STALE
      STALE <doc> <- <path>[, <path> ...] (<n> commits)
                                                    paths the doc cites that n commits changed after the
                                                    doc's own last commit
      GONE <doc> <- <path>                          a cited path that git history had and HEAD has not
      UNCOVERED <dir>                               only with a STAMP: a source folder (depth 2 at most)
                                                    changed since the stamp that no doc cites; 20 at most,
                                                    then UNCOVERED ... <n> more
      ADR-DUP <number> <file> <file> [...]          two ADR files share a number
      BROKEN <doc>:<line> <target>                  a relative markdown link that does not resolve
      DOCS: OK | DOCS: STALE <n> | DOCS: MISSING    n counts STALE, GONE, ADR-DUP and BROKEN lines;
                                                    MISSING: no docs home
      The docs are every *.md under the home and the ADR folder, plus each file listed in F (docs.txt,
      one path per line) that lies in the repo. A doc cites a path with backticks (`src/api/`,
      `src/a.ts:12`) or a markdown link (resolved from the doc's folder). Paths inside the home, the ADR
      folder or the doc list are not citations. A doc is judged by its last commit: an edit not yet
      committed still shows STALE. --format json prints the same data as one object.
  adr next --title T [--title T ...]
      ADR: <abs path> NUMBER <NNNN>                 one line per title, consecutive numbers; creates nothing.
                                                    Width: the existing files' width, else 4 digits
  adr list
      <NNNN> <status> <title> <file>                one line per ADR, in number order; then ADR-LIST: <n>
  adr index [--check]
      ADR-INDEX: <abs> <count>                      rewrites the table between <!-- tempo-docs:adr-index -->
                                                    and <!-- /tempo-docs:adr-index --> in <adr>/index.md,
                                                    creating the file (and folder) when missing
      ADR-INDEX: <abs> <count> CURRENT|OUTDATED     --check: writes nothing; OUTDATED when the file is
                                                    missing or its table differs from the ADR files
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
from collections import Counter
from pathlib import Path

MARKER_RE = re.compile(r"<!--\s*tempo-docs:\s*refreshed\s+([0-9a-fA-F]{7,40})\s+(\d{4}-\d{2}-\d{2})\s*-->")
IDX_OPEN = "<!-- tempo-docs:adr-index -->"
IDX_CLOSE = "<!-- /tempo-docs:adr-index -->"
ADR_FILE_RE = re.compile(r"^(\d+)-.+\.md$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
TICK_RE = re.compile(r"`([^`\n]+)`")
LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)\n]*[\"'])?\s*\)")
LINE_SUFFIX_RE = re.compile(r"(?::L?\d+(?:-L?\d+)?|#L\d+(?:-L\d+)?)$")
SKIP_DIRS = {".tempo", ".git", "node_modules", "build", "dist", "out", "target", "vendor", ".dart_tool",
             ".gradle", ".idea", ".vscode", "__pycache__", ".venv", "venv", "coverage", ".next", ".nuxt",
             "Pods", ".pytest_cache", ".mypy_cache", "bin", "obj", "tmp"}
UNCOVERED_CAP = 20
DEFAULT_WIDTH = 4


class Fail(Exception):
    pass


def git(repo, *args):
    """stdout of a git call in `repo`, or None when it fails."""
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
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
        home = Path(a.home or "docs")
        self.home = (home if home.is_absolute() else self.repo / home).resolve()
        adr = Path(a.adr) if a.adr else self.home / "adr"
        self.adr = (adr if adr.is_absolute() else self.repo / adr).resolve()
        self.index = self.home / "index.md"


# ---------- ADRs ----------

def adr_files(ctx):
    """[(number int, digits str, path)] sorted by number then name."""
    if not ctx.adr.is_dir():
        return []
    out = []
    for p in ctx.adr.iterdir():
        m = ADR_FILE_RE.match(p.name)
        if p.is_file() and m:
            out.append((int(m.group(1)), m.group(1), p))
    return sorted(out, key=lambda t: (t[0], t[2].name))


def adr_width(files):
    if not files:
        return DEFAULT_WIDTH
    counts = Counter(len(d) for _, d, _ in files)
    top = max(counts.values())
    return max(w for w, c in counts.items() if c == top)


def adr_next_number(files):
    return (max(n for n, _, _ in files) + 1) if files else 1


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
    files = adr_files(ctx)
    n, width = adr_next_number(files), adr_width(files)
    for t in a.title:
        num = str(n).zfill(width)
        print(f"ADR: {ctx.adr / (num + '-' + slug(t) + '.md')} NUMBER {num}")
        n += 1


def cmd_adr_list(ctx, a):
    files = adr_files(ctx)
    for _, digits, p in files:
        title, status = adr_meta(p)
        print(f"{digits} {status} {title} {rel(ctx.repo, p)}")
    print(f"ADR-LIST: {len(files)}")


def cmd_adr_index(ctx, a):
    files = adr_files(ctx)
    rows = ["| ADR | Title | Status |", "|---|---|---|"]
    for _, digits, p in files:
        title, status = adr_meta(p)
        esc = lambda s: s.replace("|", "\\|")
        rows.append(f"| [{digits}]({p.name}) | {esc(title)} | {esc(status)} |")
    block = "\n".join([IDX_OPEN, *rows, IDX_CLOSE])
    path = ctx.adr / "index.md"
    try:
        if not a.check:
            ctx.adr.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8") if path.exists() else (
            "# Architecture decisions\n\n"
            "Generated by `tempo_docs.py adr index`. Do not edit the table by hand.\n\n")
        if IDX_OPEN in text and IDX_CLOSE in text and text.index(IDX_OPEN) < text.index(IDX_CLOSE):
            head, rest = text.split(IDX_OPEN, 1)
            tail = rest.split(IDX_CLOSE, 1)[1]
            new = head + block + tail
        else:
            new = text.rstrip("\n") + "\n\n" + block + "\n"
        if a.check:
            state = "CURRENT" if path.exists() and new == text else "OUTDATED"
            print(f"ADR-INDEX: {path} {len(files)} {state}")
            return
        if new != text:
            path.write_text(new, encoding="utf-8")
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
    text = ctx.index.read_text(encoding="utf-8")
    kept = [l for l in text.splitlines() if not MARKER_RE.search(l)]
    while kept and not kept[-1].strip():
        kept.pop()
    kept += ["", f"<!-- tempo-docs: refreshed {sha} {today} -->"]
    ctx.index.write_text("\n".join(kept) + "\n", encoding="utf-8")
    print(f"STAMP: {sha} {today}")


# ---------- docs and citations ----------

def doc_set(ctx, docs_file):
    found = set()
    for root in (ctx.home, ctx.adr):
        if root.is_dir():
            found.update(p.resolve() for p in root.rglob("*.md") if p.is_file())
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
    """Markdown link targets on a line, inline code removed."""
    return LINK_RE.findall(TICK_RE.sub("", line))


def is_external(t):
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", t)) or t.startswith(("#", "//"))


def clean_path(tok):
    tok = tok.strip().strip("\"'")
    if not tok or re.search(r"\s", tok) or tok.startswith(("/", "~", "-")) or "://" in tok:
        return None
    if re.search(r"[*{}<>$|()\[\]]", tok):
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
        for t in link_targets(line):
            if is_external(t):
                continue
            t = t.split("#", 1)[0].split("?", 1)[0]
            if not t:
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
            for t in link_targets(line):
                if is_external(t):
                    continue
                target = t.split("#", 1)[0].split("?", 1)[0]
                if not target:
                    continue
                p = (ctx.repo / target.lstrip("/")) if target.startswith("/") else (d.parent / target)
                if not p.exists():
                    out.append((rel(ctx.repo, d), n, t))
    return out


# ---------- status ----------

def head_paths(ctx):
    """(files, dirs) at HEAD, or (None, None) without a commit."""
    out = git(ctx.repo, "ls-tree", "-r", "-z", "--name-only", "HEAD")
    if out is None:
        return None, None
    files = {f for f in out.split("\0") if f}
    dirs = set()
    for f in files:
        parts = f.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    return files, dirs


def deleted_ever(ctx):
    out = git(ctx.repo, "log", "--no-renames", "--diff-filter=D", "--format=", "--name-only", "-z", "HEAD") or ""
    files = {f.strip("\n") for f in out.split("\0") if f.strip("\n")}
    dirs = set()
    for f in files:
        parts = f.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    return files | dirs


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


def status(ctx, docs_file):
    files_at_head, dirs_at_head = head_paths(ctx)
    has_head = files_at_head is not None
    docs = doc_set(ctx, docs_file)
    doc_rels = {rel(ctx.repo, d) for d in docs}
    gone_set = deleted_ever(ctx) if has_head else set()
    stamp = read_stamp(ctx)
    adrs = adr_files(ctx)
    width = adr_width(adrs)
    res = {
        "home": {"path": str(ctx.home), "exists": ctx.home.is_dir()},
        "index": {"path": str(ctx.index),
                  "state": "MISSING" if not ctx.index.is_file() else ("MARKED" if stamp else "UNMARKED")},
        "stamp": {"sha": stamp[0], "date": stamp[1]} if stamp else None,
        "adr": {"path": str(ctx.adr), "exists": ctx.adr.is_dir(), "count": len(adrs),
                "next": str(adr_next_number(adrs)).zfill(width)},
        "new": [], "stale": [], "gone": [], "uncovered": [], "uncovered_more": 0, "adr_dup": [], "broken": [],
    }
    all_cites = set()
    cache = {}
    for d in docs:
        drel = rel(ctx.repo, d)
        text = d.read_text(encoding="utf-8", errors="replace")
        cites = {p for p in citations(text, drel) if not is_doc_path(ctx, p, doc_rels)}
        if has_head:
            live = {p for p in cites if p in files_at_head or p in dirs_at_head or (ctx.repo / p).exists()}
            gone = sorted(p for p in cites - live if p in gone_set)
        else:
            live = {p for p in cites if (ctx.repo / p).exists()}
            gone = []
        all_cites |= live
        res["gone"] += [{"doc": drel, "path": p} for p in gone]
        last = (git(ctx.repo, "log", "-1", "--format=%H", "--", drel) or "").strip() if has_head else ""
        if not last:
            res["new"].append(drel)
            continue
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
    if stamp and has_head and git(ctx.repo, "cat-file", "-e", f"{stamp[0]}^{{commit}}") is not None:
        changed = (git(ctx.repo, "diff", "--no-renames", "--name-only", stamp[0], "HEAD") or "").split("\n")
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
    for n, digits, p in adrs:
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
    print(f"STAMP: {res['stamp']['sha']} {res['stamp']['date']}" if res["stamp"] else "STAMP: NONE")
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
