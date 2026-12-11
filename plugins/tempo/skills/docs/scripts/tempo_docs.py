#!/usr/bin/env python3
"""TEMPO docs: check the project's docs against the code, number, index and merge ADRs, move docs, stamp the index.

Standard library only, plus git. It never commits and never edits a doc's prose: only `adr index` (the table
between the index markers), `stamp` (index.md's last line), `move` and `adr merge` (link targets, citations,
ADR numbers) write files.

Usage: tempo_docs.py <command> [--repo R] [--home H] [--adr A] [args]
  --repo R  the repo (default: the working directory). --home H the docs home, repo-relative (default docs).
  --adr A   an ADR folder, repo-relative (default <home>/adr). An absolute --home or --adr inside R is made
            relative; one outside R is exit 2. status and links take --adr more than once (per-area ADR
            folders): the first is the default. Every other command works on one folder: a second --adr is exit 2.
  An ADR file is NNNN-title.md, with an optional ADR prefix (ADR-001-x.md, adr_0001_x.md; 1 to 5 digits, - or _
  after the number), or YYYY-MM-DD-title.md. Number 0 and any name holding "template" are not ADRs.

  status [--format text|json] [--docs-file F]
      HOME: <abs> EXISTS|MISSING
      INDEX: <abs> MARKED|BUILDING|UNMARKED|MISSING MARKED: index.md holds the stamp line; BUILDING: it holds
                                                    <!-- tempo-docs: building --> (a build not finished)
      STAMP: <sha12> <date> | STAMP: NONE
      STAMP: <sha12> <date> UNKNOWN, using <sha12>|ROOT
                                                    the stamp commit is not in history: UNCOVERED counts
                                                    from the last commit before <date> (ROOT: none, every
                                                    file counts)
      SHALLOW                                       a shallow clone: history is cut, STALE undercounts; a doc
                                                    whose last commit is a boundary commit is NEW
      ADR: <abs> <count> NEXT <number> | ADR: <abs> MISSING NEXT 0001
                                                    one line per --adr folder, the default first
      NEW <doc>                                     a doc with no commit yet: not judged for STALE
      STALE <doc> <- <path>[, <path> ...] (<n> commits)
                                                    paths the doc cites that n commits changed after their
                                                    base. A cited path's base is the latest of: the stamp
                                                    commit when HEAD descends from it (or the UNKNOWN
                                                    fallback commit), the last commit that changed both the
                                                    doc and the path, the doc's first commit. So a doc edit
                                                    acknowledges only the paths its own commit changed, and
                                                    a new stamp acknowledges every doc.
      GONE <doc> <- <path>                          a cited path git tracked at the doc's last commit and
                                                    does not track at HEAD
      UNCOVERED <dir>                               only with a STAMP: a source folder (depth 2 at most)
                                                    added to or changed since the stamp, still at HEAD, that
                                                    no doc cites; 20 at most, then UNCOVERED ... <n> more
      ADR-DUP <number> <file> <file> [...]          two ADR files of one folder share a number (two folders
                                                    may each hold the same number)
      BROKEN <doc>:<line> <target>                  a relative markdown link that does not resolve
      DOCS: OK | DOCS: STALE <n> | DOCS: MISSING    n counts STALE, GONE, ADR-DUP and BROKEN lines;
                                                    MISSING: no docs home
      The docs are every *.md under the home and the ADR folders (gitignored files and build or package
      folders left out), plus each file listed in F (docs.txt, one path per line) that lies in the repo.
      A doc cites a path with backticks (`src/api/`, `src/a.ts:12:5`, `app/[id]/page.tsx`) or a markdown
      link, inline or a reference definition `[id]: path` (resolved from the doc's folder, %-decoded). Fenced
      code (closed only by the same character, at least as long), indented code outside lists and HTML
      comments are not read. Paths inside the home, an ADR folder or the doc list are not citations. A doc is
      judged by its commits: an edit not yet committed still shows STALE. A .md file directly in an ADR folder
      (ADRs, index.md, README.md) is never judged STALE or GONE; its citations count for UNCOVERED and its
      links are checked. --format json prints the same data as one object (stamp.found false and stamp.base
      for UNKNOWN; adr the default folder, adrs every folder; shallow true|false).
  adr next --title T [--title T ...]
      ADR: <repo-relative path> NUMBER <NNNN>       one line per title, consecutive numbers; creates nothing.
                                                    Width, prefix and separator: the existing files' (most
                                                    common), else 4 digits and none. A date-named folder
                                                    (YYYY-MM-DD-title.md files): today's date in place of the
                                                    number, and no ADR-DUP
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
  adr merge --from <folder> [--dry-run]
      MERGED <old> -> <new> ADR-<old> -> ADR-<new>  each ADR of <folder> (number order, then date-named), moved
                                                    into --adr with the next number as adr next gives it (a
                                                    date-named target: a date-named ADR keeps its date, the
                                                    others take today's). Its `# ADR-N` header takes the new
                                                    number, `Formerly: ADR-<old> in <folder>` goes right under
                                                    the header, and ADR-<old> references to merged siblings in
                                                    the merged files take their new numbers
      LEFT <folder>/index.md                        an index in <folder> is not moved
      RELINKED <file>:<line>                        a markdown link (anywhere in the repo) to a merged file
      REF <file>:<line> <old path>|ADR-<old>        a mention not rewritten: a merged file's path in a tracked
                                                    non-Markdown file, or ADR-<old> outside the merged files
                                                    (ambiguous: the target may hold the same number)
      ADR-MERGE: OK <n> REFS <n>                    --dry-run prints the same and changes nothing. The
                                                    target index is not touched: run adr index after
  move --from <path> --to <path> [--dry-run]
      MOVED <from> -> <to>                          per file: git mv (an untracked file: renamed). Exit 2 when
                                                    --to exists, a path is outside the repo, or a moved file
                                                    has uncommitted changes
      RELINKED <file>:<line>                        a rewritten markdown link (inline, angled, reference
                                                    definition, image; anchor kept) in a tracked *.md or *.mdx
                                                    file that resolved to a moved path, a link inside a moved
                                                    file to an unmoved path, or a backticked repo-relative
                                                    citation of a moved path
      REF <file>:<line> <old path>                  a mention of the moved path left in a tracked non-Markdown
                                                    text file (code, config): never rewritten
      MOVE: OK <files> <links> REFS <n>             --dry-run prints the same and changes nothing
  stamp, adr index, move and adr merge keep each file's newline style (LF or CRLF).
  stamp [--sha S]
      STAMP: <sha12> <date>                         writes or replaces index.md's last line
                                                    <!-- tempo-docs: refreshed <sha12> <YYYY-MM-DD> -->
                                                    and drops a <!-- tempo-docs: building --> line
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
from urllib.parse import quote, unquote
from collections import Counter
from pathlib import Path

for _s in (sys.stdout, sys.stderr):  # paths and ADR titles may hold any character; a cp1252 console cannot
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

MARKER_RE = re.compile(r"<!--\s*tempo-docs:\s*refreshed\s+([0-9a-fA-F]{7,40})\s+(\d{4}-\d{2}-\d{2})\s*-->")
BUILDING_RE = re.compile(r"<!--\s*tempo-docs:\s*building\s*-->")
IDX_OPEN = "<!-- tempo-docs:adr-index -->"
IDX_CLOSE = "<!-- /tempo-docs:adr-index -->"
ADR_NUM_RE = re.compile(r"(?i)^((?:adr[-_]?)?)(\d{1,5})([-_]).+\.md$")
ADR_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-.+\.md$")
ADR_REF_RE = re.compile(r"\bADR[-\s]?(\d{1,5})\b")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
LIST_RE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:\s|$)")
TICK_RE = re.compile(r"`([^`\n]+)`")
LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|((?:[^()\s<>]|\([^()\s]*\))+))"
                     r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?\s*\)")
REFDEF_RE = re.compile(r"^ {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*(?:<([^>\n]+)>|(\S+))")
LINE_SUFFIX_RE = re.compile(r"(?::L?\d+(?::\d+)?(?:-L?\d+(?::\d+)?)?|#L\d+(?:-L\d+)?)$")
SKIP_DIRS = {".tempo", ".git", "node_modules", "build", "dist", "out", "target", "vendor", ".dart_tool",
             ".gradle", ".idea", ".vscode", "__pycache__", ".venv", "venv", "coverage", ".next", ".nuxt",
             "Pods", ".pytest_cache", ".mypy_cache", "bin", "obj", "tmp"}
DOC_SKIP_DIRS = {".git", ".tempo", "node_modules", "build", "dist", "target", ".dart_tool", ".idea", ".gradle",
                 ".venv", "venv", "__pycache__"}  # same set as tempo_config.py DOC_SKIP_DIRS
MD_EXT = (".md", ".mdx")
UNCOVERED_CAP = 20
DEFAULT_WIDTH = 4
TEXT_MAX = 2_000_000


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
        self.adrs = list(dict.fromkeys(self.inner("--adr", x) for x in a.adr or ())) or [self.home / "adr"]
        self.adr = self.adrs[0]
        self.index = self.home / "index.md"

    def inner(self, flag, value):
        """A path inside the repo: repo-relative, or absolute inside --repo."""
        p = Path(value)
        p = (p if p.is_absolute() else self.repo / p).resolve()
        if not inside(p.as_posix(), self.repo.as_posix()):
            raise Fail(f"{flag} {value} is outside the repo {self.repo}; pass it repo-relative")
        return p


def one_adr(a):
    if len(a.adr or ()) > 1:
        raise Fail("this command works on one ADR folder: pass --adr once")


def read_nl(path):
    """(text with \\n newlines, the file's newline)."""
    raw = path.read_bytes().decode("utf-8", errors="replace")
    return raw.replace("\r\n", "\n"), "\r\n" if "\r\n" in raw else "\n"


def write_nl(path, text, nl):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace("\n", nl))


def parse_log(out):
    """[(sha, [files])] from `git log --format=%x01%H --name-only`."""
    res = []
    for chunk in (out or "").split("\x01")[1:]:
        lines = [l for l in chunk.splitlines() if l.strip()]
        if lines:
            res.append((lines[0], lines[1:]))
    return res


# ---------- ADRs ----------

def adr_files(folder):
    """(dated, [(number int, label str, path)]): numbered files by number then name, then date-named files
    (YYYY-MM-DD-title.md, label the date) by name. dated: the folder is date-named (more dated than numbered
    files): no numbering and no ADR-DUP."""
    if not folder.is_dir():
        return False, []
    nums, dates = [], []
    for p in folder.iterdir():
        if not p.is_file() or "template" in p.name.lower():
            continue
        m = ADR_DATE_RE.match(p.name)
        if m:
            dates.append((0, m.group(1), p))
            continue
        m = ADR_NUM_RE.match(p.name)
        if m and int(m.group(2)):
            nums.append((int(m.group(2)), m.group(2), p))
    nums.sort(key=lambda t: (t[0], t[2].name))
    dates.sort(key=lambda t: t[2].name)
    return len(dates) > len(nums), nums + dates


def adr_numbered(files):
    return [f for f in files if not ADR_DATE_RE.match(f[2].name)]


def most_common(values, default):
    counts = Counter(values)
    if not counts:
        return default
    top = max(counts.values())
    return max(v for v, c in counts.items() if c == top)


def adr_width(files):
    return most_common([len(d) for _, d, _ in adr_numbered(files)], DEFAULT_WIDTH)


def adr_style(files):
    """(prefix, separator) the folder's numbered files use most, e.g. ("ADR-", "-"); else ("", "-")."""
    ms = [ADR_NUM_RE.match(p.name) for _, _, p in adr_numbered(files)]
    return most_common([(m.group(1), m.group(3)) for m in ms], ("", "-"))


def adr_next(dated, files):
    """Next ADR label: today's date in a date-named folder, else the next number."""
    if dated:
        return datetime.date.today().isoformat()
    nums = adr_numbered(files)
    return str((max(n for n, _, _ in nums) + 1) if nums else 1).zfill(adr_width(files))


def adr_name(dated, files, label, rest):
    """File name for an ADR labelled `label` whose name after the number is `rest` (slug.md)."""
    if dated:
        return f"{label}-{rest}"
    prefix, sep = adr_style(files)
    return f"{prefix}{label}{sep}{rest}"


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
    one_adr(a)
    dated, files = adr_files(ctx.adr)
    label = adr_next(dated, files)
    for t in a.title:
        print(f"ADR: {rel(ctx.repo, ctx.adr / adr_name(dated, files, label, slug(t) + '.md'))} NUMBER {label}")
        if not dated:
            label = str(int(label) + 1).zfill(len(label))


def cmd_adr_list(ctx, a):
    one_adr(a)
    _, files = adr_files(ctx.adr)
    for _, label, p in files:
        title, status = adr_meta(p)
        print(f"{label} {status} {title} {rel(ctx.repo, p)}")
    print(f"ADR-LIST: {len(files)}")


def has_markers(text):
    return IDX_OPEN in text and IDX_CLOSE in text and text.index(IDX_OPEN) < text.index(IDX_CLOSE)


def cmd_adr_index(ctx, a):
    one_adr(a)
    _, files = adr_files(ctx.adr)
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
    kept = [l for l in text.split("\n") if not MARKER_RE.search(l) and not BUILDING_RE.search(l)]
    while kept and not kept[-1].strip():
        kept.pop()
    kept += ["", f"<!-- tempo-docs: refreshed {sha} {today} -->"]
    write_nl(ctx.index, "\n".join(kept) + "\n", nl)
    print(f"STAMP: {sha} {today}")


# ---------- docs and citations ----------

def doc_set(ctx, docs_file):
    """Every *.md under the home and the ADR folders (tracked or untracked, not gitignored, no DOC_SKIP_DIRS
    folder), plus each repo file docs_file lists."""
    found = set()
    roots = [r for r in (ctx.home, *ctx.adrs) if r.is_dir()]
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
    """(line number, line) of prose: fenced code (closed by a fence of the same character, at least as long),
    indented code outside lists and HTML comments (over several lines too) left out."""
    fence, in_comment, in_list, prev_blank, prev_code = None, False, False, True, False
    for i, line in enumerate(text.split("\n"), 1):
        if fence:
            m = FENCE_RE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence, prev_blank, prev_code = None, True, False
            continue
        if not in_comment:
            m = FENCE_RE.match(line)
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = (m.group(1)[0], len(m.group(1)))
                continue
            if line.startswith(("    ", "\t")) and line.strip() and not in_list and (prev_blank or prev_code):
                prev_blank, prev_code = False, True
                continue
        out, rest = [], line
        while rest:
            if in_comment:
                j = rest.find("-->")
                if j < 0:
                    break
                rest, in_comment = rest[j + 3:], False
            else:
                j = rest.find("<!--")
                if j < 0:
                    out.append(rest)
                    break
                out.append(rest[:j])
                rest, in_comment = rest[j + 4:], True
        if not line.strip():
            prev_blank = True
        else:
            if LIST_RE.match(line):
                in_list = True
            elif not line.startswith((" ", "\t")):
                in_list = False
            prev_blank = False
        prev_code = False
        yield i, "".join(out)


def link_spans(line):
    """(start, end, target) of each markdown link destination on a line: inline links and images (the
    target without its angle brackets) and a reference definition `[id]: target`; inline code left out."""
    masked = TICK_RE.sub(lambda m: " " * len(m.group(0)), line)
    out = []
    for m in LINK_RE.finditer(masked):
        g = 1 if m.group(1) is not None else 2
        out.append((m.start(g), m.end(g), m.group(g)))
    m = REFDEF_RE.match(masked)
    if m:
        g = 1 if m.group(1) is not None else 2
        out.append((m.start(g), m.end(g), m.group(g)))
    return out


def link_targets(line):
    """Markdown link targets on a line: (raw target, decoded path without #/?)."""
    return [(t, unquote(t.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")) for _, _, t in link_spans(line)]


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
    return parse_log(git(ctx.repo, "log", "--no-renames", "--format=%x01%H", "--name-only", f"{since}..HEAD"))


def shallow_bounds(ctx):
    """(shallow, the boundary commits of a shallow clone)."""
    if (git(ctx.repo, "rev-parse", "--is-shallow-repository") or "").strip() != "true":
        return False, set()
    p = Path((git(ctx.repo, "rev-parse", "--git-path", "shallow") or "").strip())
    p = p if p.is_absolute() else ctx.repo / p
    try:
        return True, set(p.read_text(encoding="utf-8").split())
    except OSError:
        return True, set()


def is_doc_path(ctx, p, doc_rels):
    return (p in doc_rels or inside(p, rel(ctx.repo, ctx.home)) or inside(p, ".tempo")
            or any(inside(p, rel(ctx.repo, a)) for a in ctx.adrs))


def is_adr(ctx, d):
    """Any .md directly in an ADR folder (ADRs, index.md, README.md): never judged."""
    return d.parent in ctx.adrs and d.suffix.lower() == ".md"


def adr_info(ctx, folder):
    dated, files = adr_files(folder)
    return {"path": str(folder), "exists": folder.is_dir(), "count": len(files), "next": adr_next(dated, files)}


def status(ctx, docs_file):
    files_at_head, dirs_at_head = tree_paths(ctx)
    has_head = files_at_head is not None
    docs = doc_set(ctx, docs_file)
    doc_rels = {rel(ctx.repo, d) for d in docs}
    stamp = read_stamp(ctx)
    found, base = stamp_base(ctx, stamp) if stamp and has_head else (False, None)
    floor = None  # R1 (a): the stamp commit HEAD descends from, or the UNKNOWN fallback commit
    if found and git(ctx.repo, "merge-base", "--is-ancestor", base, "HEAD") is not None:
        floor = base
    elif stamp and not found and base not in (None, "ROOT"):
        floor = base
    shallow, bounds = shallow_bounds(ctx) if has_head else (False, set())
    index_text = ctx.index.read_text(encoding="utf-8", errors="replace") if ctx.index.is_file() else None
    adrs = [adr_info(ctx, f) for f in ctx.adrs]
    res = {
        "home": {"path": str(ctx.home), "exists": ctx.home.is_dir()},
        "index": {"path": str(ctx.index),
                  "state": "MISSING" if index_text is None else "BUILDING" if BUILDING_RE.search(index_text)
                  else "MARKED" if stamp else "UNMARKED"},
        "stamp": {"sha": stamp[0], "date": stamp[1], "found": found, "base": base} if stamp else None,
        "shallow": shallow,
        "adr": adrs[0], "adrs": adrs,
        "new": [], "stale": [], "gone": [], "uncovered": [], "uncovered_more": 0, "adr_dup": [], "broken": [],
    }
    all_cites = set()
    since, after, trees = {}, {}, {}
    for d in docs:
        drel = rel(ctx.repo, d)
        text = d.read_text(encoding="utf-8", errors="replace")
        cites = {p for p in citations(text, drel) if not is_doc_path(ctx, p, doc_rels)}
        tracked = {p for p in cites if p in files_at_head or p in dirs_at_head} if has_head else set()
        live = tracked | {p for p in cites - tracked if (ctx.repo / p).exists()}
        all_cites |= live
        if is_adr(ctx, d):  # never edited: its citations count for UNCOVERED, it is never judged
            continue
        hist = parse_log(git(ctx.repo, "log", "--full-diff", "--no-renames", "--format=%x01%H", "--name-only",
                             "--", drel)) if has_head else []
        if not hist or hist[0][0] in bounds:
            res["new"].append(drel)
            continue
        last, first = hist[0][0], hist[-1][0]
        if cites - tracked:
            if last not in trees:
                trees[last] = tree_paths(ctx, last)
            was_files, was_dirs = trees[last]
            res["gone"] += [{"doc": drel, "path": p} for p in sorted(cites - tracked)
                            if p in (was_files or ()) or p in (was_dirs or ())]
        if first not in since:
            since[first] = commits_since(ctx, first)
        hit_paths, hit_commits = set(), set()
        for p in live:
            both = next((s for s, fs in hist if any(inside(f, p) for f in fs)), None)
            bases = frozenset(b for b in (first, floor, both) if b)
            if bases != {first} and bases not in after:
                after[bases] = set((git(ctx.repo, "rev-list", "HEAD", "--not", *sorted(bases)) or "").split())
            for sha, changed in since[first]:
                if (bases == {first} or sha in after[bases]) and any(inside(f, p) for f in changed):
                    hit_paths.add(p)
                    hit_commits.add(sha)
        if hit_paths:
            res["stale"].append({"doc": drel, "paths": sorted(hit_paths), "commits": len(hit_commits)})
    if base:
        if base == "ROOT":
            changed = sorted(files_at_head)
        else:
            changed = (git(ctx.repo, "diff", "--no-renames", "--diff-filter=d", "--name-only", "-z", base, "HEAD")
                       or "").split("\0")
        keys = set()
        for f in filter(None, changed):
            parts = f.split("/")[:-1]
            if not parts or any(x in SKIP_DIRS for x in parts[:2]):
                continue
            key = "/".join(parts[:2])
            if key not in dirs_at_head or is_doc_path(ctx, key, doc_rels):
                continue
            keys.add(key)
        unc = sorted(k for k in keys
                     if not any(inside(c, k) or inside(k, c) for c in all_cites))
        res["uncovered"] = unc[:UNCOVERED_CAP]
        res["uncovered_more"] = max(0, len(unc) - UNCOVERED_CAP)
    for folder in ctx.adrs:
        dated, files = adr_files(folder)
        by_num = {}
        for n, digits, p in ([] if dated else adr_numbered(files)):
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
    h, i = res["home"], res["index"]
    print(f"HOME: {h['path']} {'EXISTS' if h['exists'] else 'MISSING'}")
    print(f"INDEX: {i['path']} {i['state']}")
    st = res["stamp"]
    if not st:
        print("STAMP: NONE")
    elif st["found"]:
        print(f"STAMP: {st['sha']} {st['date']}")
    else:
        print(f"STAMP: {st['sha']} {st['date']} UNKNOWN" + (f", using {st['base']}" if st["base"] else ""))
    if res["shallow"]:
        print("SHALLOW")
    for a in res["adrs"]:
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


# ---------- move and adr merge ----------

def ls_files(ctx, *args):
    out = git(ctx.repo, "ls-files", "-z", *args)
    if out is None:
        raise Fail(f"{ctx.repo} is not a git repo")
    return [f for f in out.split("\0") if f]


def relink(raw, f_old, f_new, mover):
    """The new link target when the file holding it moves from f_old to f_new and its target moves by
    `mover`, or None when it still resolves. Keeps the anchor or query, a leading /, %-encoding."""
    if is_external(raw):
        return None
    cut = min([i for i in (raw.find("#"), raw.find("?")) if i >= 0], default=len(raw))
    path, suffix = raw[:cut], raw[cut:]
    dec = unquote(path).replace("\\", "/")
    if not dec:
        return None
    root = dec.startswith("/")
    old = posixpath.normpath(dec.lstrip("/") if root else posixpath.join(posixpath.dirname(f_old), dec))
    if old == "." or old.startswith("../") or old == "..":
        return None
    new = mover(old) or old
    if root:
        if new == old:
            return None
        out = "/" + new
    else:
        d_new = posixpath.dirname(f_new)
        if posixpath.normpath(posixpath.join(d_new, dec)) == new:
            return None
        out = posixpath.relpath(new, d_new or ".")
    if dec.endswith("/"):
        out += "/"
    if "%" in path or " " in out:
        out = quote(out, safe="/()[]+@!$&',;=:~*")
    return out + suffix


def recite(code, mover):
    """A backticked repo-relative citation of a moved path, rewritten; else None."""
    if "\\" in code:
        return None
    p = clean_path(code)
    new = mover(p) if p else None
    i = code.find(p) if new else -1
    return code[:i] + new + code[i + len(p):] if i >= 0 else None


def rewrite_line(line, dest_fn, tick_fn, text_fn=None):
    """(new line, rewritten links and citations): dest_fn per link target, tick_fn per inline code, text_fn
    on the rest. Each returns the new text or None to keep it."""
    spans = [(s, e, dest_fn, t) for s, e, t in link_spans(line)]
    spans += [(m.start(1), m.end(1), tick_fn, m.group(1)) for m in TICK_RE.finditer(line)]
    out, pos, n = [], 0, 0
    keep = lambda seg: (text_fn(seg) if text_fn else seg)
    for s, e, fn, t in sorted(spans, key=lambda x: x[0]):
        if s < pos:
            continue
        out.append(keep(line[pos:s]))
        new = fn(t)
        n += new is not None and new != t
        out.append(t if new is None else new)
        pos = e
    out.append(keep(line[pos:]))
    return "".join(out), n


def plan_edits(ctx, moved_files, mover, per_file=None):
    """Rewrite in memory every tracked Markdown file and each moved one: links to moved paths, links inside
    moved files, backticked citations. per_file: {old path: (text_fn, post_fn)} for extra edits.
    Returns ({old path: (text, newline)} for changed files, [(new path, line)] per rewritten link)."""
    mds = {f for f in ls_files(ctx) if f.lower().endswith(MD_EXT)}
    mds |= {f for f in moved_files if f.lower().endswith(MD_EXT)}
    edits, relinked = {}, []
    for f in sorted(mds):
        path = ctx.repo / f
        if not path.is_file():
            continue
        text, nl = read_nl(path)
        f_new = mover(f) or f
        text_fn, post_fn = (per_file or {}).get(f, (None, None))
        lines = text.split("\n")
        for n, _ in prose_lines(text):
            new, k = rewrite_line(lines[n - 1], lambda raw: relink(raw, f, f_new, mover),
                                  lambda code: recite(code, mover), text_fn)
            lines[n - 1] = new
            relinked += [(f_new, n)] * k
        new_text = "\n".join(lines)
        if post_fn:
            new_text = post_fn(new_text)
        if new_text != text:
            edits[f] = (new_text, nl)
    return edits, relinked


def text_lines(ctx, f):
    """Lines of a tracked text file (None for a binary, missing or huge one)."""
    try:
        data = (ctx.repo / f).read_bytes()
    except OSError:
        return None
    if len(data) > TEXT_MAX or b"\0" in data[:8000]:
        return None
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").split("\n")


def path_refs(ctx, olds, folder, mover):
    """(file, line, old) per mention of a moved path in a tracked non-Markdown text file. A one-segment folder
    counts only followed by a slash."""
    pats = []
    for old in olds:
        tail = "/" if folder and "/" not in old else r"(?![\w-]|\.\w)"
        pats.append((old, re.compile(r"(?:(?<=\./)|(?<![\w./-]))" + re.escape(old) + tail)))
    out = []
    for f in ls_files(ctx):
        if f.lower().endswith(MD_EXT):
            continue
        lines = text_lines(ctx, f)
        for n, line in enumerate(lines or (), 1):
            out += [(mover(f) or f, n, old) for old, pat in pats if pat.search(line)]
    return out


def dirty(ctx, paths):
    """Tracked files among paths with uncommitted changes (staged or not)."""
    out = git(ctx.repo, "status", "--porcelain", "-z", "--", *paths) or ""
    return [e[3:] for e in out.split("\0") if len(e) > 3 and e[2] == " " and e[:2] != "??"]


def apply_moves(ctx, moves, edits, mover):
    tracked = set(ls_files(ctx))
    try:
        for old, new in moves:
            (ctx.repo / new).parent.mkdir(parents=True, exist_ok=True)
            if old in tracked:
                if git(ctx.repo, "mv", "--", old, new) is None:
                    raise Fail(f"git mv {old} {new} failed")
            else:
                os.replace(ctx.repo / old, ctx.repo / new)
        for old, (text, nl) in edits.items():
            write_nl(ctx.repo / (mover(old) or old), text, nl)
    except OSError as e:
        raise Fail(f"cannot move: {e}")


def prune(folder):
    """Remove the empty folders left under `folder`, the folder itself included."""
    if not folder.is_dir():
        return
    for d, _, _ in sorted(os.walk(folder), key=lambda t: -len(t[0])):
        try:
            os.rmdir(d)
        except OSError:
            pass


def cmd_move(ctx, a):
    src, dst = ctx.inner("--from", a.src), ctx.inner("--to", a.to)
    s, d = rel(ctx.repo, src), rel(ctx.repo, dst)
    if not src.exists():
        raise Fail(f"--from {a.src} does not exist")
    if s == "." or d == ".":
        raise Fail("--from and --to must not be the repo root")
    if dst.exists() or os.path.lexists(dst):
        raise Fail(f"--to {d} exists")
    if inside(d, s):
        raise Fail(f"--to {d} is inside --from {s}")
    if src.is_file():
        files = [s]
    else:
        files = sorted(set(ls_files(ctx, "--", s)) | set(ls_files(ctx, "-o", "--exclude-standard", "--", s)))
    if not files:
        raise Fail(f"--from {s} holds no file to move")
    bad = dirty(ctx, files)
    if bad:
        raise Fail(f"uncommitted changes in {', '.join(bad)}; commit or stash them first")
    mover = lambda p: d + p[len(s):] if inside(p, s) else None
    moves = [(f, mover(f)) for f in files]
    edits, relinked = plan_edits(ctx, files, mover)
    refs = path_refs(ctx, [s], src.is_dir(), mover)
    for old, new in moves:
        print(f"MOVED {old} -> {new}")
    for f, n in relinked:
        print(f"RELINKED {f}:{n}")
    for f, n, old in refs:
        print(f"REF {f}:{n} {old}")
    if not a.dry_run:
        apply_moves(ctx, moves, edits, mover)
        if src.is_dir():
            prune(src)
    print(f"MOVE: OK {len(moves)} {len(relinked)} REFS {len(refs)}")


def cmd_adr_merge(ctx, a):
    one_adr(a)
    src = ctx.inner("--from", a.src)
    s, target = rel(ctx.repo, src), rel(ctx.repo, ctx.adr)
    if not src.is_dir():
        raise Fail(f"--from {a.src} is not a folder")
    if src == ctx.adr:
        raise Fail(f"--from {s} is the target ADR folder")
    _, files = adr_files(src)
    if not files:
        raise Fail(f"--from {s} holds no ADR file")
    dated, existing = adr_files(ctx.adr)
    label, today = adr_next(dated, existing), datetime.date.today().isoformat()
    moves, rows, renum, own = [], [], {}, {}
    for n, old_label, p in files:
        if ADR_DATE_RE.match(p.name):
            rest, new_label = p.name[11:], old_label if dated else label
        else:
            rest, new_label = p.name[ADR_NUM_RE.match(p.name).end(3):], today if dated else label
            renum.setdefault(n, new_label)
        if not dated:
            label = str(int(label) + 1).zfill(len(label))
        old, new = rel(ctx.repo, p), f"{target}/{adr_name(dated, existing, new_label, rest)}"
        if (ctx.repo / new).exists() or new in own.values():
            raise Fail(f"{new} exists")
        moves.append((old, new))
        rows.append((old, new, old_label, new_label))
        own[old] = new
    bad = dirty(ctx, [o for o, _ in moves])
    if bad:
        raise Fail(f"uncommitted changes in {', '.join(bad)}; commit or stash them first")
    mover = own.get
    sib = (lambda seg: ADR_REF_RE.sub(
        lambda m: f"ADR-{renum[int(m.group(1))]}" if int(m.group(1)) in renum else m.group(0), seg)
           ) if renum and not dated else None

    def post(old_label, new_label):
        def fn(text):
            lines = text.split("\n")
            h = next((i for i, l in enumerate(lines) if l.startswith("# ")), None)
            if h is not None and not dated:
                lines[h] = ADR_REF_RE.sub(f"ADR-{new_label}", lines[h], count=1)
            lines.insert(0 if h is None else h + 1, f"Formerly: ADR-{old_label} in {s}")
            return "\n".join(lines)
        return fn

    per_file = {old: (sib, post(ol, nl)) for old, _, ol, nl in rows}
    edits, relinked = plan_edits(ctx, list(own), mover, per_file)
    refs = [(f, n, old) for f, n, old in path_refs(ctx, list(own), False, mover)]
    olds = {n: lab for n, lab, p in adr_numbered(files)}
    for f in ls_files(ctx):
        if f in own:
            continue
        in_target = posixpath.dirname(f) == target
        for n, line in enumerate(text_lines(ctx, f) or (), 1):
            if line.startswith("Formerly: ") or (in_target and line.startswith("# ")):
                continue  # a target ADR's own header or an earlier merge's note
            for num in dict.fromkeys(int(m.group(1)) for m in ADR_REF_RE.finditer(line)):
                if num in olds:
                    refs.append((f, n, f"ADR-{olds[num]}"))
    for old, new, ol, nl in rows:
        print(f"MERGED {old} -> {new} ADR-{ol} -> ADR-{nl}")
    if (src / "index.md").is_file():
        print(f"LEFT {s}/index.md")
    for f, n in relinked:
        print(f"RELINKED {f}:{n}")
    for f, n, old in refs:
        print(f"REF {f}:{n} {old}")
    if not a.dry_run:
        ctx.adr.mkdir(parents=True, exist_ok=True)
        apply_moves(ctx, moves, edits, mover)
        prune(src)
    print(f"ADR-MERGE: OK {len(moves)} REFS {len(refs)}")


# ---------- main ----------

def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo")
    common.add_argument("--home")
    common.add_argument("--adr", action="append")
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
    s = sub.add_parser("move", parents=[common])
    s.add_argument("--from", dest="src", required=True)
    s.add_argument("--to", required=True)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_move)
    adr = sub.add_parser("adr").add_subparsers(dest="adr_cmd", required=True)
    s = adr.add_parser("next", parents=[common])
    s.add_argument("--title", action="append", required=True)
    s.set_defaults(fn=cmd_adr_next)
    s = adr.add_parser("list", parents=[common])
    s.set_defaults(fn=cmd_adr_list)
    s = adr.add_parser("index", parents=[common])
    s.add_argument("--check", action="store_true")
    s.set_defaults(fn=cmd_adr_index)
    s = adr.add_parser("merge", parents=[common])
    s.add_argument("--from", dest="src", required=True)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_adr_merge)
    a = ap.parse_args(argv)
    try:
        a.fn(Ctx(a), a)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
