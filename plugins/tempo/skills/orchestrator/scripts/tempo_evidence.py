#!/usr/bin/env python3
"""TEMPO QA evidence: put the QA report a push rests on into its PR, screenshots and responses included.

Used by SHIP (orchestrator 3.12) once the PR is open, after every later push a QA round checked (3.10.7, 3.12.1),
and by a workspace task's joint QA (6.8). A reviewer reads, in one PR comment, each criterion: what was done, what
was seen, the screenshot inline, the saved response or log, and the regression run.

Nothing is committed or pushed anywhere: the screenshots and videos go up as comment attachments
(`gh pr comment --attach`, the GitHub CLI's own upload; it needs push access to the repo, which TEMPO has). GitHub
serves them only to people who can read the repo when it is private. Text evidence goes into the comment as
redacted excerpts; the whole file stays local.

Usage: tempo_evidence.py <command> --repo DIR ...
  render  --task DIR --report FILE [--criteria FILE ...] --out FILE [--task-branch B] [--head SHA]
          [--worktree-root DIR] [--labels FILE] [--doc-only-move] [--standalone]
                    read the QA report (qa-rN.md or qa-joint-rN.md; it must be PASS) and the evidence files its
                    criteria cite under <task>/qa/, and write the comment body to FILE, which must be in <task>/qa/. --criteria takes the files
                    that hold the criteria text (spec.md, repro.md, wo-01.md, plan.md, task.md for DW-n). The task
                    branch names the comment: --task-branch, else the task's `task_branch`; in a joint
                    report it also picks the repo's own §1 line, and of several on that branch the one whose
                    commit --repo holds. --head is the pushed head: when it is not the QA
                    head, the two must have the same tree (FOLD), else ERROR; but <task>/stamp-moves.txt (one
                    `<FROM> <HEAD>` line per base update QA did not repeat, or doc-only move before one: `tempo_base.py carry`, 3.12.1) may lead from the QA head to it, and
                    the footer then says the pushed head was not retested. --doc-only-move accepts another
                    tree: the orchestrator passes it only after `tempo_config.py bars` printed BARS: NONE for every
                    path changed since the QA head (3.12), and the comment's footer says only docs changed after QA.
                    --standalone: a /tempo:qa report on a PR TEMPO may not own (orchestrator 12): a FAIL report is
                    posted too, its heading names the result and says it is a report, and nothing was fixed; its marker
                    carries the QA task's id (<task>'s folder name), so it is a comment of its own. --labels is a JSON
                    object that
                    translates the comment's fixed words (the keys `labels` prints) into the project's `language`;
                    a key it leaves out stays English, and each value keeps the English one's {placeholders}.
                    Images (png, gif, jpg, svg) and videos (mp4, mov, webm) up to 10 MB, at most 50, are
                    referenced in the body by their path relative to FILE (`![AC-2 AC-2.png](AC-2.png)`): `post`
                    attaches them and gh rewrites each reference to the uploaded file. Text evidence (responses,
                    logs, test output) goes in as an excerpt, redacted: auth and cookie headers (curl -H, -u, -b,
                    HAR entries and JSON or JS objects too), bearer tokens, JWTs, PEM private keys, known token
                    shapes, passwords, secrets and tokens in JSON, YAML and key=value, credentials in URLs, this
                    machine's home path; the repo path, --worktree-root and any .tempo/ path become <repo>,
                    <worktree> and <local path>. Any other file (a trace .zip, .webp) stays local and is named.
                    Prints:
                      BODY: <FILE>  ATTACH: <n>  LEAKS: <n>
                      MISSING: <cited path>        a cited evidence file that does not exist
                      SKIPPED: <path> (<why>)      named, not attached (another type, over 10 MB, past 50)
                      LEAK: body: <line>           a line still naming a local id, WO-/ESC- or a .tempo/ path
                      ERROR: <why>                 nothing written (exit 2): a FAIL report, a stale head
                    Exit 3 when any LEAK line printed: rewrite those lines in FILE (name the thing instead),
                    then post.
  labels            print the comment's fixed words, in English, as the JSON object --labels takes
  post    --pr N --body FILE
                    post FILE as a PR comment: `gh pr comment N --body-file FILE --attach <file> ...` with every
                    local image or video the body references, run in FILE's folder, so every gh version matches
                    each reference to its file. Skipped when the PR already has a comment with the same marker (the
                    round and head the body was rendered for, so a resume never posts twice). Then it reads the
                    comment back: a reference gh left local (a broken image, its upload appended at the end) is
                    pointed at that upload and the comment updated; an already posted comment is checked the same
                    way. A gh without --attach posts the comment with each screenshot named instead. Refuses a body
                    with a LEAK line (exit 3). Prints
                      POSTED: <url>  ATTACHED: <n>  |  POSTED: already <url>  |  LEAK: <line>  |  ERROR: <why> (exit 2)
                      FIXED: <n> screenshots ...   after POSTED, when it had to move uploads back to their references
                    Then the task's earlier QA comments on the PR (the same `qa-series` line: task, branch, and task
                    or joint report) are minimized as outdated, also on `already`, so a resume finishes it. A
                    --standalone body has no such line. Never fails the post. Prints
                      HIDDEN: <n> earlier QA comment(s) ...   |  WARN: ... not hidden: <why>

Prose (criterion, steps, observed) is posted with `@name` and `#12` broken by a zero-width space, so the comment
notifies no one and links no issue.

Standard library only, plus `gh` (and `git` for --head).
"""
import argparse
import codecs
import hashlib
import json
import os
import re
import string
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_state  # noqa: E402

if sys.platform == "win32":
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".svg"}   # what GitHub takes as a comment attachment
VIDEO = {".mp4", ".mov", ".webm"}
MAX_ATTACH = 10 * 1024 * 1024       # GitHub's limit for images, and for videos on a free plan
MAX_FILES = 50                      # gh attaches up to 50 files per command
EXCERPT_LINES = 40
EXCERPT_CHARS = 4000
BODY_LIMIT = 60000                  # a GitHub comment holds 65536 characters

# The fixed words of the comment body. `labels` prints them; a project whose config sets another `language` passes
# a translation to `render --labels`. Each value keeps the {placeholders} of the English one.
LABELS_EN = {
    "qa": "QA",
    "joint_qa": "Joint QA",
    "heading": "{title}: PASS, {passed} of {total} criteria (round {round})",
    "standalone_heading": "{title} report: {result}, {passed} of {total} criteria pass (round {round})",
    "standalone_note": "Report only: nothing was changed on this branch.",
    "checked": "Checked on {head}{of_branch}, in the running product where a criterion changes behaviour, "
               "and by the test that asserts it where it does not.",
    "of_branch": " of {branch}",
    "pushed_head": "the pushed head",
    "same_tree": " (the pushed {pushed} has the same tree)",
    "environment": "Environment",
    "by": "by {who}",
    "steps": "Steps",
    "observed": "Observed",
    "evidence": "Evidence",
    "missing": "missing",
    "excerpt_left_out": "excerpt left out: the comment would pass GitHub's size",
    "kept_local": "kept local: {note}",
    "not_attached": "not attached",
    "too_big": "{size} MB, over GitHub's {limit} MB",
    "too_many": "past the {limit} files gh attaches to one comment",
    "supporting": "Supporting test",
    "regression": "Regression",
    "cut": "cut at GitHub's comment size",
    "doc_only_move": "Only docs changed after QA: the pushed {pushed} differs from {head} in docs alone.",
    "stamp_only_move": "The branch was updated onto its base after QA, and the update touched no criterion: "
                       "the pushed {pushed} was not retested; QA checked {head}.",
}


def placeholders(text):
    """The {placeholders} format() fills in text, as written ({{ escapes are not fields). ValueError on a stray brace."""
    out = []
    for _, name, spec, conv in string.Formatter().parse(text):
        if name is None:
            continue
        if spec or conv or not re.fullmatch(r"\w+", name):
            raise ValueError(f"{{{name}...}} is not a plain placeholder")
        out.append(name)
    return sorted(out)
ZW = "\u200b"
LABELS = ("Method", "By", "Steps", "Observed", "Evidence", "Supporting")
RESULT_LINE = re.compile(r"^((?:AC|DW)-\d+[a-z]?):\s*(PASS|FAIL|BLOCKED|STAGE|NOT BUILT)\b\.?\s*(.*)$", re.S)
EVIDENCE_PATH = re.compile(r"qa/[\w./@+%=-]+")
BRANCH_LINE = re.compile(r"Branch:\s*(\S+)\s+at\s+([0-9a-f]{7,40})\b")
LOCAL_MEDIA = re.compile(r"!\[[^\]\n]*\]\((?!https?://)([^)\s]+)\)")
LEAKS = [
    (re.compile(r"\.tempo/"), ".tempo/ path"),
    (re.compile(r"\bT-\d{3,}\b"), "local task id"),
    (re.compile(r"\bWO-\d+\b"), "work order id"),
    (re.compile(r"\bESC-\d+\b"), "escalation id"),
    # QA-<KEY> and INV-<KEY>, with a `claim --more` suffix -2, -3 ...: a Jira-style key in any case (QA-AV-12,
    # INV-gh-7-2) or a GitHub issue number (#215 -> QA-215, INV-215-2). A zero-padded tail (INV-2024-001) is not one.
    (re.compile(r"\b(?:QA|INV)-(?:[A-Za-z][A-Za-z0-9_]*-)?\d+(?:-[1-9]\d*)?(?![\w-])"), "local QA or investigation id"),
]
TEMPO_PATH = re.compile(r"""[^\s'"()\[\]<>`]*\.tempo/[^\s'"()\[\]<>`]*""")

HEADERS = r"(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|api-key|x-auth-token|x-csrf-token|x-xsrf-token)"
KEY = (r"[A-Za-z0-9_.-]*(?:passw(?:or)?d|secret|token|api[_-]?key|apikey|private[_-]?key|credential|session[_-]?id"
       r"|signature)[A-Za-z0-9_.-]*")
QUOTED = r"""(?:"(?:[^"\\\n]|\\.)*"|'[^'\n]*')"""
NOT_SECRET = r"(?!<)(?!\d{1,6}\b)"   # already redacted, or a short number (max_tokens=512)
REDACTIONS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"), "<redacted private key>"),
    # headers, indented or with curl's > and < too
    (re.compile(r"(?im)^(\s*(?:[<>]\s*)?" + HEADERS + r"\s*:\s*).+$"), r"\1<redacted>"),
    (re.compile(r"""(?i)((?:-H|--header)\s+['"]?\s*""" + HEADERS + r"""\s*:\s*)[^'"\n]+"""), r"\1<redacted>"),
    # curl -u user:pass and -b name=value (git checkout -b feat/x stays: no = in it)
    (re.compile(r"""((?:^|\s)(?:-u|--user)\s+)(?:"[^"\n]*:[^"\n]*"|'[^'\n]*:[^'\n]*'|[^\s'"]*:[^\s'"]*)"""), r"\1<redacted>"),
    (re.compile(r"""((?:^|\s)(?:-b|--cookie)\s+)(?:"[^"\n]*=[^"\n]*"|'[^'\n]*=[^'\n]*'|[^\s'"]*=[^\s'"]*)"""), r"\1<redacted>"),
    # HAR and other {"name": "Cookie", "value": "..."} header objects
    (re.compile(r'(?i)("name"\s*:\s*"' + HEADERS + r'"\s*,\s*"value"\s*:\s*)"(?:[^"\\]|\\.)*"'), r'\1"<redacted>"'),
    # headers inside one-line JSON or a JS object: {"cookie": "..."}, { authorization: '...' } (request dumps)
    (re.compile(r"""(?i)((?<![\w-])["']?""" + HEADERS + r"""["']?\s*:\s*)(?:"(?:[^"\\]|\\.)*"|'[^'\n]*')"""), r'\1"<redacted>"'),
    # an auth scheme with a token-shaped value (a digit or a symbol in it, so "Basic settings" stays)
    (re.compile(r"(?i)\b(bearer|basic)\s+(?=[A-Za-z0-9._~+/=-]*[\d._~+/=-])[A-Za-z0-9._~+/=-]{8,}"), r"\1 <redacted>"),
    # credentials in URLs: up to the last @ before the host, so a password holding @ goes whole
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s]*@"), r"\1<redacted>@"),
    # "key": "value" (JSON), key=value and key: value (YAML, env, query strings); unquoted values after ":" must
    # hold a digit or a symbol, so prose such as "Password: Required" stays
    (re.compile(r'(?i)("' + KEY + r'"\s*:\s*)"(?:[^"\\]|\\.)*"'), r'\1"<redacted>"'),
    (re.compile(r"(?i)(\b" + KEY + r"\s*=\s*)" + NOT_SECRET + r"(?:" + QUOTED + r"""|[^\s&,;'"]+)"""), r"\1<redacted>"),
    (re.compile(r"(?i)(\b" + KEY + r"\s*:\s*)" + NOT_SECRET
                + r"(?:" + QUOTED + r"""|(?=[^\s,;'"]*[\d_./+=$-])[^\s,;'"]{4,})"""), r"\1<redacted>"),
    # JWTs and well-known token shapes
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "<redacted-jwt>"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}"
                r"|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})\b"), "<redacted>"),
]


class Fail(Exception):
    pass


# ---------- the report ----------

def sections(text):
    """{number: [bullet, ...]} with continuation lines joined to their bullet."""
    out, cur, lines = {}, None, text.splitlines()
    for line, quoted in zip(lines, tempo_state.quoted(lines)):
        if quoted:  # a heading or a list inside a ``` fence is quoted text
            if cur:
                cur[-1] += " " + line.strip()
            continue
        m = re.match(r"^##\s+(\d+)\b", line)
        if m:
            cur = out.setdefault(int(m.group(1)), [])
            continue
        if line.startswith("## "):
            cur = None  # an unnumbered section (## Learned, ## Changes) belongs to no numbered one
            continue
        if cur is None or line.startswith("#"):
            continue
        if line.startswith("- "):
            cur.append(line[2:].strip())
        elif line.strip() and cur:
            cur[-1] += " " + line.strip()
        elif line.strip():
            cur.append(line.strip())
    return out


def fields(rest):
    """Split 'Method: X. Steps: Y. Observed: Z. Evidence: W.' into {label: value}, labels in their fixed order."""
    found, pos = [], 0
    for label in LABELS:
        m = re.compile(r"(?:^|(?<=\s))" + label + r":\s*").search(rest, pos)
        if m:
            found.append((label, m.start(), m.end()))
            pos = m.end()
    out = {}
    for i, (label, _, end) in enumerate(found):
        stop = found[i + 1][1] if i + 1 < len(found) else len(rest)
        out[label] = rest[end:stop].strip().rstrip(".").strip()
    return out


def parse_report(text, tbranch=""):
    s = sections(text)
    title = text.splitlines()[0] if text else ""
    rnd = re.search(r"/\s*R(\d+)", title)
    heads = [m.groups() for m in (BRANCH_LINE.search(x) for x in s.get(1, [])) if m]
    # a joint report has one line per repo, and one ticket gives every repo the same branch name: own_head picks
    heads = [h for b, h in heads if b == tbranch] or [h for _, h in heads]
    result = " ".join(s.get(6, []))
    results = []
    for item in s.get(3, []):
        m = RESULT_LINE.match(item)
        if m:
            results.append({"tag": m.group(1), "status": m.group(2), **fields(m.group(3))})
    return {
        "round": int(rnd.group(1)) if rnd else 1,
        "head": heads[0] if heads else "",
        "heads": heads,
        "environment": s.get(2, []),
        "results": results,
        "regression": s.get(4, []),
        "result": "PASS" if re.match(r"\s*PASS\b", result) else ("FAIL" if result else ""),
    }


def criteria_text(files):
    """{AC-n or DW-n: criterion words} from spec.md, repro.md, wo-01.md, plan.md, task.md."""
    out = {}
    for f in files:
        try:
            text = Path(f).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            m = re.match(r"^\s*-\s*\[(AC-\d+[a-z]?)\]\s*(.+)$", line) or re.match(r"^\s*-\s*(DW-\d+):\s*(.+)$", line)
            if m and m.group(1) not in out:
                words = re.split(r"\s+(?:Test|Live|Design):\s", m.group(2), maxsplit=1)[0].strip()
                if "{{" not in words:
                    out[m.group(1)] = words
    return out


# ---------- redaction, paths and leaks ----------

def path_pattern(path):
    """A regex for a local path in any spelling a log uses: / or \\ or JSON's \\\\, any case, a whole segment."""
    parts = [re.escape(p) for p in re.split(r"[\\/]+", str(path).rstrip("\\/")) if p]
    if not parts:
        return None
    sep = r"(?:/|\\\\|\\)"
    lead = sep if str(path)[:1] in "/\\" else ""
    return re.compile(lead + sep.join(parts) + r"(?![\w.-])", re.I)


def redact_secrets(text):
    """`text` with secrets taken out; paths stay (tempo_brief.py refuses a file this changes)."""
    for pat, repl in REDACTIONS:
        text = pat.sub(repl, text)
    return text


def redact(text, paths=()):
    text = redact_secrets(text)
    for path, name in sorted(paths, key=lambda x: -len(str(x[0]))):
        pat = path_pattern(path)
        if pat:
            if name == "<worktree>":   # the worktree's own folder carries the local task id
                text = re.compile(pat.pattern + r"(?:(?:/|\\\\|\\)[^\s/\\'\"]+)?", re.I).sub(name, text)
            else:
                text = pat.sub(name, text)
    text = TEMPO_PATH.sub("<local path>", text)
    home = path_pattern(Path.home())
    return home.sub("~", text) if home and len(str(Path.home())) > 1 else text


def quiet(text):
    """No @mention and no #123 link from posted prose."""
    text = re.sub(r"(?<![^\s(\[])@(?=[A-Za-z0-9])", "@" + ZW, text)   # only at a word's start: user@host stays
    return re.sub(r"(?<![^\s(\[])#(?=\d)", "#" + ZW, text)


def leaks(text, where="body", base=None):
    """Lines naming a local id, WO-/ESC- or a .tempo/ path. With base (the body file's folder), the target of a
    reference to a file there is left out: post attaches it and gh replaces it with the upload's URL. Alt text, and
    a reference to a file that is not there, are checked like any other text."""
    out = []
    if base is not None:
        def target(m):
            return m.group(0).replace(f"({m.group(1)})", "()") if attach_path(base, m.group(1)) else m.group(0)
        text = LOCAL_MEDIA.sub(target, text)
    for line in text.splitlines():
        for pat, why in LEAKS:
            if pat.search(line):
                out.append(f"{where}: {line.strip()[:200]}  ({why})")
                break
    return out


CODE = re.compile(r"(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)|(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\2(?!`)")   # a code span ends at its paragraph


def media_refs(text):
    """The local image and video references gh sees: LOCAL_MEDIA matches outside fenced blocks and inline code, where
    markdown makes no image of them (an excerpt quoting `![x](a.png)` stays text, and gh leaves it alone)."""
    code = [m.span() for m in CODE.finditer(text)]
    return [m for m in LOCAL_MEDIA.finditer(text) if not any(a <= m.start() < b for a, b in code)]


def sub_refs(text, fn):
    """text with each reference media_refs finds replaced by fn(match)."""
    out, pos = [], 0
    for m in media_refs(text):
        out += [text[pos:m.start()], fn(m)]
        pos = m.end()
    return "".join(out) + text[pos:]


def attach_path(base, ref):
    """The file a body reference names: the body's folder joined with the reference. post runs gh in that folder and
    names each file from there, so gh's match agrees with it. None when no file is there."""
    path = os.path.normpath(os.path.join(str(base), ref))
    return path if os.path.isfile(path) else None


def decode(data):
    """The text of a file, or None when it is binary. A UTF-16 file (PowerShell's >) is read by its BOM."""
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                return None
    head = data[:4096]
    if b"\x00" in head:
        return None
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)   # a character cut at 4096 is fine
    except UnicodeDecodeError:
        return None
    return data.decode("utf-8", errors="replace")


# ---------- gh and git ----------

def gh(cwd, *args, stdin=None):
    try:
        r = subprocess.run(["gh", *args], cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        raise Fail("gh is not installed")
    return r.returncode, r.stdout, r.stderr


def git_tree(repo, rev):
    r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{tree}}"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def own_head(repo, heads):
    """The one of a report's commits that `repo` holds (as tempo_audit.held picks it), else the first."""
    return next((h for h in heads if git_tree(repo, h)), heads[0] if heads else "")


def trail(repo, record, qa_head):
    """[(commit, tree)] that the last QA PASS covers, from its own head on: each line of record (`<FROM> <HEAD>`, a base
    update QA did not repeat) whose FROM has the tree reached so far adds its HEAD."""
    out = [(qa_head, git_tree(repo, qa_head))]
    try:
        lines = Path(record).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return out
    for words in map(str.split, lines):
        if len(words) == 2 and out[-1][1] and git_tree(repo, words[0]) == out[-1][1] and (tree := git_tree(repo, words[1])):
            out.append((words[1], tree))
    return out


def stamp_moved(repo, record, qa_head, head_tree):
    """Whether those updates lead from the QA head to head_tree."""
    return bool(head_tree) and any(tree == head_tree for _, tree in trail(repo, record, qa_head))


def task_branch(args):
    """--task-branch, else the task's state.json; the main checkout stays on the base, so HEAD is not it."""
    if args.task_branch:
        return args.task_branch
    return (tempo_state.read(args.task) or {}).get("task_branch") or ""


# ---------- render ----------

def excerpt(text):
    lines = text.splitlines()
    cut = "\n".join(lines[:EXCERPT_LINES])
    more = len(lines) > EXCERPT_LINES
    if len(cut) > EXCERPT_CHARS:
        cut, more = cut[:EXCERPT_CHARS], True
    return cut.replace("```", "``" + ZW + "`") + ("\n…" if more else "")


def collect(task, results):
    """[(result index, rel path under qa/, Path or None)], design side-by-sides added for + DESIGN criteria."""
    qa = Path(task) / "qa"
    out, seen = [], set()
    for i, r in enumerate(results):
        cited = [p.rstrip(".,;:)") for p in EVIDENCE_PATH.findall(r.get("Evidence", ""))]
        if "DESIGN" in r.get("Method", "") and (qa / "design").is_dir():
            cited += [f"qa/design/{p.name}" for p in sorted((qa / "design").glob(f"{r['tag']}-*-side.png"))]
        for c in cited:
            rel = c[len("qa/"):]
            if (i, rel) in seen:
                continue
            seen.add((i, rel))
            p = qa / rel
            out.append((i, rel, p if p.is_file() and qa.resolve() in p.resolve().parents else None))
    return out


def render(args):
    try:
        tempo_state.read(args.task)  # a task that is not imported ends the render, also when nothing more is read of it
    except tempo_state.NotThisFolder:  # a copy of a task's folder: its documents still render
        pass
    report = Path(args.report)
    tbranch = task_branch(args)
    rep = parse_report(report.read_text(encoding="utf-8", errors="replace"), tbranch)
    if len(rep["heads"]) > 1:
        rep["head"] = own_head(args.repo, rep["heads"])
    if rep["result"] != "PASS" and not (getattr(args, "standalone", False) and rep["result"] == "FAIL"):
        raise Fail(f"{report.name} is {rep['result'] or 'without a result'}; only the PASS round a push rests on is posted")
    qa_dir = os.path.normpath(str((Path(args.task) / "qa").absolute()))
    if os.path.normpath(str(Path(args.out).absolute().parent)) != qa_dir and \
            not os.path.normpath(str(Path(args.out).absolute())).startswith(qa_dir + os.sep):
        raise Fail(f"--out must be in {qa_dir}: the body references its files from there")
    labels = load_labels(args.labels)
    pushed, footer = "", ""
    if args.head and not rep["head"]:
        raise Fail(f"{report.name} names no `Branch: <branch> at <commit>` in §1, so the pushed head cannot be checked")
    if args.head and not args.head.startswith(rep["head"]) and not rep["head"].startswith(args.head):
        qa_tree, head_tree = git_tree(args.repo, rep["head"]), git_tree(args.repo, args.head)
        if qa_tree and qa_tree == head_tree:
            pushed = args.head
        elif args.doc_only_move and qa_tree and head_tree:
            footer = labels["doc_only_move"].format(pushed=f"`{args.head[:10]}`", head=f"`{rep['head'][:10]}`")
        elif stamp_moved(args.repo, Path(args.task) / "stamp-moves.txt", rep["head"], head_tree):
            footer = labels["stamp_only_move"].format(pushed=f"`{args.head[:10]}`", head=f"`{rep['head'][:10]}`")
        else:
            raise Fail(f"QA checked {rep['head'][:10]}, the pushed head is {args.head[:10]} with another tree: QA again first")
    crit = criteria_text(args.criteria or [])
    joint = report.name.startswith("qa-joint")

    def spellings(path, name):   # as given and resolved: macOS logs /var/... and /private/var/...
        return [(x, name) for x in dict.fromkeys([path.absolute(), path.resolve()])]
    paths = spellings(Path(args.repo), "<repo>")
    if args.worktree_root:
        root = Path(args.worktree_root)
        paths = spellings(root if root.is_absolute() else Path(args.repo) / root, "<worktree>") + paths
    out_dir = Path(args.out).absolute().parent
    evid = collect(args.task, rep["results"])
    msgs, prepared, attached = [], {}, 0
    for i, rel, p in evid:
        if p is None:
            msgs.append(f"MISSING: qa/{rel}")
            continue
        if rel in prepared:
            continue
        ext = p.suffix.lower()
        if ext in IMAGE or ext in VIDEO:
            size = p.stat().st_size
            if size > MAX_ATTACH:
                why = labels["too_big"].format(size=size // (1024 * 1024), limit=MAX_ATTACH // (1024 * 1024))
            elif attached >= MAX_FILES:
                why = labels["too_many"].format(limit=MAX_FILES)
            else:
                attached += 1
                ref = Path(os.path.relpath(p.absolute(), out_dir)).as_posix()
                prepared[rel] = {"kind": "video" if ext in VIDEO else "image", "ref": ref}
                continue
            msgs.append(f"SKIPPED: qa/{rel} ({why})")
            prepared[rel] = {"kind": "local", "note": why}
            continue
        text = decode(p.read_bytes())
        if text is None:
            msgs.append(f"SKIPPED: qa/{rel} (not text, and GitHub takes no attachment of this type)")
            prepared[rel] = {"kind": "local", "note": labels["not_attached"]}
        else:
            prepared[rel] = {"kind": "text", "excerpt": excerpt(redact(text, paths))}
    # a /tempo:qa report is its own comment: its QA id joins the marker (QA-AV-12 and QA-AV-12-2 at one head differ)
    standalone = Path(args.task).absolute().name if getattr(args, "standalone", False) else False
    ctx = (rep, crit, evid, prepared, tbranch, joint, paths, pushed, standalone,
           "" if standalone else series(Path(args.task).absolute().name, tbranch, joint))
    footer = f"\n---\n\n{footer}\n" if footer else ""   # after the cut too: it says what QA did not see
    body = compose(*ctx, labels=labels)
    if len(body) + len(footer) > BODY_LIMIT:
        body = compose(*ctx, excerpts=False, labels=labels)
    if len(body) + len(footer) > BODY_LIMIT:
        body = body[:BODY_LIMIT - len(footer)] + f"\n\n… ({labels['cut']})\n"
    body += footer
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(body, encoding="utf-8")
    found = leaks(body, base=out_dir)
    print(f"BODY: {args.out}  ATTACH: {len({m.group(1) for m in media_refs(body)})}  LEAKS: {len(found)}")
    for m in msgs:
        print(m)
    for line in found:
        print(f"LEAK: {line}")
    return 3 if found else 0


def marker(rep, tbranch, joint, standalone=None):
    """The idempotency marker post looks for. A task's own QA comment: branch, round and head. A /tempo:qa report
    (standalone, the QA task's id): that id too, so it never matches the owning task's comment or an earlier QA."""
    kind = f"qa:{standalone}" if standalone else ("joint" if joint else "task")
    key = f"{tbranch}|{kind}|r{rep['round']}|{rep['head']}"
    return f"<!-- qa-evidence {hashlib.sha1(key.encode()).hexdigest()[:16]} -->"


def series(task, tbranch, joint):
    """The line every round of one task's QA comment shares, so post can hide the earlier rounds. The joint report's
    comments are a series of their own. A /tempo:qa report has none: it hides nothing and is never hidden."""
    key = f"{task}|{tbranch}|{'joint' if joint else 'task'}"
    return f"<!-- qa-series {hashlib.sha1(key.encode()).hexdigest()[:16]} -->"


def load_labels(path):
    """LABELS_EN with the translations in the JSON file at path laid over it. A key the English set lacks, or a value
    whose {placeholders} differ from the English one, is an error: the body would lose a number or a link."""
    labels = dict(LABELS_EN)
    if not path:
        return labels
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise Fail(f"{path}: the labels file must hold one JSON object")
    for key, value in data.items():
        if key not in LABELS_EN:
            raise Fail(f"{path}: unknown label '{key}' (`labels` prints the known ones)")
        if not isinstance(value, str) or not value.strip():
            raise Fail(f"{path}: label '{key}' must be a non-empty string")
        want = placeholders(LABELS_EN[key])
        try:
            got = placeholders(value)
        except ValueError:
            raise Fail(f"{path}: label '{key}' holds a brace that is not a plain {{placeholder}}; "
                       "write a literal brace as {{ or }}")
        if want != got:
            raise Fail(f"{path}: label '{key}' must keep the placeholders {want or 'none'}, each once and plain, "
                       f"it has {got or 'none'}")
        labels[key] = value
    return labels


def compose(rep, crit, evid, prepared, tbranch, joint, paths, pushed, standalone=False, shared="", excerpts=True,
            labels=None):
    L = labels or LABELS_EN

    def prose(t):
        return quiet(redact(t, paths))
    total = len([r for r in rep["results"] if r["tag"].startswith("AC-")])
    passed = len([r for r in rep["results"] if r["tag"].startswith("AC-") and r["status"] == "PASS"])
    head = f"`{rep['head'][:10]}`" if rep["head"] else L["pushed_head"]
    if pushed:
        head += L["same_tree"].format(pushed=f"`{pushed[:10]}`")
    title = L["joint_qa"] if joint else L["qa"]
    heading = (L["standalone_heading"].format(title=title, result=rep["result"], passed=passed, total=total, round=rep["round"])
               if standalone else L["heading"].format(title=title, passed=passed, total=total, round=rep["round"]))
    out = [marker(rep, tbranch, joint, standalone or None)] + ([shared] if shared else []) + [
           "## " + heading,
           ""] + ([L["standalone_note"], ""] if standalone else []) + [
           L["checked"].format(head=head, of_branch=L["of_branch"].format(branch=f"`{tbranch}`") if tbranch else ""),
           ""]
    env = [prose(e) for e in rep["environment"] if not re.match(r"(?i)data:", e)]
    if env:
        out += [f"<details><summary>{L['environment']}</summary>", ""] + [f"- {e}" for e in env] + ["", "</details>", ""]
    by_result = {}
    for i, rel, p in evid:
        by_result.setdefault(i, []).append((rel, p))
    for i, r in enumerate(rep["results"]):
        words = crit.get(r["tag"], "")
        method = r.get("Method") or (L["by"].format(who=r["By"]) if r.get("By") else "")
        out.append(f"### {r['tag']}: {r['status']}{f' · {method}' if method else ''}")
        if words:
            out.append(f"> {prose(words)}")
        out.append("")
        if r.get("Steps"):
            out += [f"**{L['steps']}:** {prose(r['Steps'])}", ""]
        if r.get("Observed"):
            out += [f"**{L['observed']}:** {prose(r['Observed'])}", ""]
        ev_text = EVIDENCE_PATH.sub("", r.get("Evidence", "")).strip(" ,;.")
        if ev_text and ev_text.upper() != "NIL":
            out += [f"**{L['evidence']}:** {prose(ev_text)}", ""]
        for rel, p in by_result.get(i, []):
            info = prepared.get(rel, {})
            if p is None:
                out.append(f"- `{rel}` ({L['missing']})")
            elif info.get("kind") == "image":
                out.append(f"![{r['tag']} {rel}]({info['ref']})")
            elif info.get("kind") == "video":
                out.append(f"![]({info['ref']})")   # alone in its paragraph: GitHub shows a player
            elif info.get("kind") == "text":
                if excerpts:
                    out += [f"<details><summary><code>{rel}</code></summary>", "", "```", info["excerpt"], "```", "",
                            "</details>"]
                else:
                    out.append(f"- `{rel}` ({L['excerpt_left_out']})")
            else:
                out.append(f"- `{rel}` ({L['kept_local'].format(note=info.get('note') or L['not_attached'])})")
            out.append("")
        if r.get("Supporting") and r["Supporting"].upper() != "NIL":
            out += [f"{L['supporting']}: {prose(r['Supporting'])}", ""]
    if rep["regression"]:
        out += [f"### {L['regression']}", ""] + [f"- {prose(x)}" for x in rep["regression"]] + [""]
    return "\n".join(out).rstrip() + "\n"


# ---------- post ----------

def media(body_file, body):
    """(attach paths, missing refs): the local images and videos the body references, as paths under the body's folder
    (symlinks not resolved), in order and once each."""
    base, out, missing = Path(body_file).absolute().parent, [], []
    for ref in (m.group(1) for m in media_refs(body)):
        p = attach_path(base, ref)
        if p is None:
            missing.append(ref)
        elif p not in out:
            out.append(p)
    return out, missing


UPLOAD = re.compile(r"!\[[^\]\n]*\]\((https://\S+)\)|(https://\S+)")


def settle(repo, url, base, files):
    """Check the posted comment at url: every reference to an attached file must point at its upload. A gh that did
    not match a reference to its file (2.100 resolved them from its working directory only) leaves it local, a broken
    image, and appends the upload at the end, one paragraph per file in --attach order. Each one is moved back to
    its reference and the comment updated. Returns how many files were moved; Fail when they cannot be."""
    m = re.search(r"#issuecomment-(\d+)$", url)
    if not m:
        raise Fail(f"gh printed no comment link ({url or 'nothing'}), so the posted images cannot be checked")
    api = f"repos/{{owner}}/{{repo}}/issues/comments/{m.group(1)}"

    def fetch():
        code, out, err = gh(repo, "api", api)
        if code != 0:
            raise Fail(f"cannot read the posted comment {url}: {err.strip()[:200]}")
        return json.loads(out)["body"]

    def local(text):   # attached files some reference still names, in --attach order
        named = {attach_path(base, m.group(1)) for m in media_refs(text)}
        return [f for f in files if f in named]

    posted = fetch()
    left = local(posted)
    if not left:
        return 0
    parts = re.split(r"((?:\r?\n){2,})", posted.rstrip())   # paragraphs, and the blank lines between them kept
    paras = parts[::2]
    tail = [UPLOAD.fullmatch(p.strip()) for p in paras[len(paras) - len(left):]] if len(left) < len(paras) else []
    if len(tail) != len(left) or not all(tail):
        raise Fail(f"gh left {len(left)} screenshot references local in {url} (broken images), and the uploads it "
                   "appended cannot be matched to them")
    upload = {f: t.group(1) or t.group(2) for f, t in zip(left, tail)}

    def point(m):
        f = attach_path(base, m.group(1))
        if f not in upload:
            return m.group(0)
        if Path(f).suffix.lower() in VIDEO:
            return upload[f]   # a bare link alone in its paragraph: GitHub shows a player
        return m.group(0)[:-len(m.group(1)) - 1] + upload[f] + ")"
    fixed = sub_refs("".join(parts[:2 * (len(paras) - len(left)) - 1]), point) + "\n"
    code, _, err = gh(repo, "api", "-X", "PATCH", api, "--input", "-", stdin=json.dumps({"body": fixed}))
    if code != 0:
        raise Fail(f"gh left {len(left)} screenshot references local in {url}, and updating the comment failed: "
                   f"{err.strip()[:200]}")
    if local(fetch()):
        raise Fail(f"gh left screenshot references local in {url}, and they are still there after the update")
    return len(left)


def unattached(body):
    """A body for a gh without --attach: each local image or video named instead of shown."""
    def name(m):
        return f"- `{Path(m.group(1)).name}` (not attached: this gh cannot attach files)"
    return sub_refs(body, name)


MINIMIZE = ("mutation($id:ID!){minimizeComment(input:{subjectId:$id,classifier:OUTDATED})"
            "{minimizedComment{isMinimized}}}")
SERIES = re.compile(r"<!-- qa-evidence [0-9a-f]+ -->\r?\n(<!-- qa-series [0-9a-f]+ -->)\r?(?:\n|$)")


def hide_older(repo, pr, url, body):
    """Minimize, as outdated, the PR's comments of this body's series that are older than the one at url: they stay
    one click away, each the record of the head it checked. Never fails the post: what goes wrong is a WARN."""
    ours, new = SERIES.match(body), re.match(r"https?://([^/]+)/.*#issuecomment-(\d+)$", url)
    if not ours or not new:
        return
    host = [] if new[1] == "github.com" else ["--hostname", new[1]]
    try:
        code, out, err = gh(repo, "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{pr}/comments",
                            "--jq", '.[] | [.id, .node_id, (.body // "")[0:120]] | @json')
        if code != 0:
            raise Fail(err.strip()[:200])
        hidden, failed = 0, ""
        for line in filter(None, out.split("\n")):   # not splitlines: gh writes U+2028 in a string as it is
            number, node, start = json.loads(line)
            older = SERIES.match(start)
            if not older or older[1] != ours[1] or number >= int(new[2]):
                continue
            code, _, err = gh(repo, "api", "graphql", *host, "-f", f"id={node}", "-f", f"query={MINIMIZE}")
            if code != 0:
                failed = err.strip()[:200]
            else:
                hidden += 1
    except (Fail, ValueError, TypeError) as e:
        print(f"WARN: the earlier QA comments were not hidden: {e}")
        return
    if hidden:
        print(f"HIDDEN: {hidden} earlier QA comment(s) of this task, as outdated")
    if failed:
        print(f"WARN: an earlier QA comment was not hidden: {failed}")


def post(args):
    body_path = Path(args.body).absolute()   # gh runs in the body's folder, so a relative path would point elsewhere
    base = body_path.parent
    body = body_path.read_text(encoding="utf-8")
    found = leaks(body, base=base)
    if found:
        for line in found:
            print(f"LEAK: {line}")
        return 3
    files, missing = media(body_path, body)
    m = re.match(r"<!-- qa-evidence [0-9a-f]+ -->", body)
    if m:
        code, out, err = gh(args.repo, "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{args.pr}/comments",
                            "--jq", f'.[] | select(.body | contains("{m.group(0)}")) | .html_url')
        if code != 0:
            raise Fail(f"cannot read the PR's comments: {err.strip()[:200]}")
        if out.strip():
            url = out.strip().splitlines()[0]
            fixed = settle(args.repo, url, base, files) if files and not missing else 0
            print(f"POSTED: already {url}")
            if fixed:
                print(f"FIXED: {fixed} screenshots gh had left as local references now show inline")
            hide_older(args.repo, args.pr, url, body)
            return 0
    if missing:
        raise Fail(f"the body references {', '.join(missing)}, which is not there (QA moved its round?): render again")
    body_file = body_path
    if files:
        code, helptext, err = gh(args.repo, "pr", "comment", "--help")
        if code != 0:
            raise Fail(f"gh pr comment --help failed: {err.strip()[:200]}")
        if "--attach" not in helptext:
            body_file = body_path.with_suffix(".named.md")
            body_file.write_text(unattached(body), encoding="utf-8")
            files = []
    # the repo's URL, not owner/name: -R owner/name would take gh's default host, not the remote's (GHES)
    code, out, err = gh(args.repo, "repo", "view", "--json", "url", "--jq", ".url")
    if code != 0 or not out.strip():
        raise Fail(f"cannot name the repo: {err.strip()[:200]}")
    # gh runs in the body's folder, and the body file and every attached file are named relative to it: each gh
    # resolves a reference there (2.100 from its working directory only, later ones from the body file's folder
    # first), and both sides of the match then go through the same working directory, symlinks and all.
    attach = [x for f in files for x in ("--attach", os.path.relpath(f, base))]
    code, out, err = gh(str(base), "pr", "comment", str(args.pr), "-R", out.strip(),
                        "--body-file", os.path.relpath(body_file, base), *attach)
    if code != 0:
        raise Fail(f"gh pr comment failed: {err.strip()[:200]}")
    url = out.strip().splitlines()[-1] if out.strip() else ""
    fixed = settle(args.repo, url, base, files) if files else 0
    print(f"POSTED: {url}  ATTACHED: {len(files)}")
    if fixed:
        print(f"FIXED: {fixed} screenshots gh had left as local references now show inline")
    hide_older(args.repo, args.pr, url, body)
    return 0


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(prog="tempo_evidence.py", description="TEMPO QA evidence on the PR")
    sp = p.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("render")
    r.add_argument("--repo", default=".")
    r.add_argument("--task", required=True)
    r.add_argument("--report", required=True)
    r.add_argument("--criteria", action="append")
    r.add_argument("--out", required=True)
    r.add_argument("--task-branch", default="")
    r.add_argument("--head", default="")
    r.add_argument("--worktree-root", default="")
    r.add_argument("--labels", default="")
    r.add_argument("--doc-only-move", action="store_true")
    r.add_argument("--standalone", action="store_true", help="a /tempo:qa report: FAIL is posted too (orchestrator 12)")
    sp.add_parser("labels").add_argument("--repo", default=".")   # taken like the others; the words are the same
    o = sp.add_parser("post")
    o.add_argument("--repo", default=".")
    o.add_argument("--pr", required=True)
    o.add_argument("--body", required=True)
    a = p.parse_args(argv)
    if a.cmd == "labels":
        print(json.dumps(LABELS_EN, indent=2, ensure_ascii=False))
        return 0
    try:
        return render(a) if a.cmd == "render" else post(a)
    except (Fail, OSError, ValueError, KeyError) as e:
        print(f"ERROR: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
