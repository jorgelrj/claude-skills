#!/usr/bin/env python3
"""TEMPO QA evidence: put the QA report a push rests on into its PR, screenshots and responses included.

Used by SHIP (orchestrator 3.12) once the PR is open, after every later push a QA round checked (3.10.7, 3.12.1),
and by a workspace task's joint QA (6.8). A reviewer reads, in one PR comment, each criterion: what was done, what
was seen, the screenshot inline, the saved response or log, and the regression run.

Usage: tempo_evidence.py <command> --repo DIR ...
  render  --task DIR --report FILE [--criteria FILE ...] --out FILE [--branch NAME] [--task-branch B]
          [--head SHA] [--worktree-root DIR] [--dry-run]
                    read the QA report (qa-rN.md or qa-joint-rN.md; it must be PASS) and the evidence files its
                    criteria cite under <task>/qa/, upload them to the evidence branch NAME of the PR's repo
                    (default qa-evidence; "" uploads nothing and names the files only), and write the comment
                    body to FILE. --criteria takes the files that hold the criteria text (spec.md, repro.md,
                    wo-01.md, plan.md, task.md for DW-n). The task branch names the folder and the comment:
                    --task-branch, else `task_branch` in <task>/state.json; in a joint report it also picks the
                    repo's own §1 line. --head is the pushed head: when it is not the QA head, the two must
                    have the same tree (FOLD), else ERROR.
                    Text evidence (responses, logs, test output) is redacted before it leaves: auth and cookie
                    headers (curl -H, -u, -b and HAR entries too), bearer tokens, JWTs, PEM private keys, known
                    token shapes, passwords, secrets and tokens in JSON, YAML and key=value, credentials in
                    URLs, this machine's home path; the repo path, --worktree-root and any .tempo/ path become
                    <repo>, <worktree> and <local path>. A file that still names a local id or WO-/ESC- after
                    that stops the upload. Files that are neither text nor an image (a trace .zip, a binary
                    log) are never uploaded: they cannot be redacted. Prints:
                      BODY: <FILE>  UPLOADED: <n>  LEAKS: <n>
                      MISSING: <cited path>        a cited evidence file that does not exist
                      SKIPPED: <path> (<why>)      not uploaded (binary, too large)
                      LEAK: <where>: <line>        a line still naming a local id, WO-/ESC- or a .tempo/ path;
                                                   <where> is `body` or the qa/ file
                      ERROR: <why>                 nothing written (exit 2): a FAIL report, a stale head,
                                                   a refused evidence branch, gh failed
                    Exit 3 when any LEAK line printed. A leak in a qa/ file uploads nothing and writes no body:
                    rewrite that line in the file (name the thing instead), then render again. A leak only in
                    the body: the files are up; rewrite those lines in FILE, then post.
                    --dry-run uploads nothing and links nothing; the body names the files.
  post    --pr N --body FILE
                    post FILE as a PR comment with `gh pr comment N --body-file FILE`, unless the PR already
                    has a comment with the same marker (the round and head the body was rendered for, so a
                    resume never posts twice). Refuses a body with a LEAK line (exit 3). Prints
                      POSTED: <url>  |  POSTED: already <url>  |  LEAK: <line>  |  ERROR: <why> (exit 2)

Upload. The files go to `<task branch>/r<N>/` on the evidence branch, an orphan branch with no workflows,
through the GitHub git data API (`gh api .../git/blobs|trees|commits|refs`): nothing is fetched or written in the
local checkout, and no `git push` runs. The branch is moved forward only (never forced); when another task moved
it first, the commit is made again on the new tip, up to 5 times. It refuses a branch under tempo/, the repo's
default branch, the task branch, and any existing branch whose tip is not an evidence commit of this script, so it
never writes into a code branch. Links pin the commit (`<repo url>/blob/<commit>/<path>?raw=true`), so they keep
working after later uploads; GitHub serves them to whoever can read the repo, a private one included.

Prose (criterion, steps, observed) is posted with `@name` and `#12` broken by a zero-width space, so the comment
notifies no one and links no issue.

Standard library only, plus `gh` (and `git` for --head).
"""
import argparse
import base64
import codecs
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

if sys.platform == "win32":
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".webp"}   # GitHub serves a raw .svg as text: it is linked, not shown
MAX_UPLOAD = 25 * 1024 * 1024       # GitHub refuses blobs past 100 MB and warns past 50 MB
EXCERPT_LINES = 40
EXCERPT_CHARS = 4000
BODY_LIMIT = 60000                  # a GitHub comment holds 65536 characters
RETRIES = 5
COMMIT_PREFIX = "QA evidence: "
ZW = "​"
LABELS = ("Method", "By", "Steps", "Observed", "Evidence", "Supporting")
RESULT_LINE = re.compile(r"^((?:AC|DW)-\d+[a-z]?):\s*(PASS|FAIL|BLOCKED|STAGE)\b\.?\s*(.*)$", re.S)
EVIDENCE_PATH = re.compile(r"qa/[\w./@+%=-]+")
BRANCH_LINE = re.compile(r"Branch:\s*(\S+)\s+at\s+([0-9a-f]{7,40})\b")
LEAKS = [
    (re.compile(r"\.tempo/"), ".tempo/ path"),
    (re.compile(r"\bT-\d{3,}\b"), "local task id"),
    (re.compile(r"\bWO-\d+\b"), "work order id"),
    (re.compile(r"\bESC-\d+\b"), "escalation id"),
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
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(\d+)\b", line)
        if m:
            cur = out.setdefault(int(m.group(1)), [])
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
    mine = [h for b, h in heads if b == tbranch]   # a joint report has one line per repo
    head = mine[0] if mine else (heads[0][1] if heads else "")
    result = " ".join(s.get(6, []))
    results = []
    for item in s.get(3, []):
        m = RESULT_LINE.match(item)
        if m:
            results.append({"tag": m.group(1), "status": m.group(2), **fields(m.group(3))})
    return {
        "round": int(rnd.group(1)) if rnd else 1,
        "head": head,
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


def redact(text, paths=()):
    for pat, repl in REDACTIONS:
        text = pat.sub(repl, text)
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


def leaks(text, where="body"):
    out = []
    for line in text.splitlines():
        for pat, why in LEAKS:
            if pat.search(line):
                out.append(f"{where}: {line.strip()[:200]}  ({why})")
                break
    return out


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


def gh_json(cwd, *args, payload=None):
    code, out, err = gh(cwd, *args, *(["--input", "-"] if payload is not None else []),
                        stdin=json.dumps(payload) if payload is not None else None)
    try:
        data = json.loads(out) if out.strip().startswith(("{", "[")) else {}
    except ValueError:
        raise Fail(f"gh {' '.join(args[:3])} gave output that is not JSON: {out[:120]!r}")
    return code, data, err


def git_tree(repo, rev):
    r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{tree}}"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def repo_info(cwd):
    code, data, err = gh_json(cwd, "repo", "view", "--json", "nameWithOwner,url,defaultBranchRef")
    if code != 0 or not data.get("nameWithOwner"):
        raise Fail(f"gh repo view failed: {err.strip() or 'no repo'}")
    return data["nameWithOwner"], data["url"].rstrip("/"), (data.get("defaultBranchRef") or {}).get("name", "")


def raced(err):
    e = err.lower()
    return "fast forward" in e or "already exists" in e


def upload(cwd, branch, tbranch, files, message):
    """files: [(path in the branch, bytes)]. Returns (commit sha, repo url). Moves the branch forward only."""
    repo, url, default = repo_info(cwd)
    if branch in {default, tbranch, "main", "master"}:
        raise Fail(f"the evidence branch cannot be {branch}: it holds code")
    api = f"repos/{repo}/git"
    blobs = []
    for path, data in files:
        code, out, err = gh_json(cwd, "api", "-X", "POST", f"{api}/blobs",
                                 payload={"content": base64.b64encode(data).decode(), "encoding": "base64"})
        if code != 0 or "sha" not in out:
            raise Fail(f"blob upload failed for {path}: {err.strip()[:200]}")
        blobs.append({"path": path, "mode": "100644", "type": "blob", "sha": out["sha"]})
    for _ in range(RETRIES):
        code, ref, err = gh_json(cwd, "api", f"{api}/ref/heads/{branch}")
        tip = ref.get("object", {}).get("sha") if code == 0 else None
        if code != 0 and "Not Found" not in err and "404" not in err:
            raise Fail(f"cannot read branch {branch}: {err.strip()[:200]}")
        tree_req = {"tree": blobs}
        if tip:
            code, commit, err = gh_json(cwd, "api", f"{api}/commits/{tip}")
            if code != 0:
                raise Fail(f"cannot read {branch} tip: {err.strip()[:200]}")
            if not str(commit.get("message", "")).startswith(COMMIT_PREFIX):
                raise Fail(f"{branch} exists and its tip is not a QA evidence commit; name another pr.evidence_branch")
            tree_req["base_tree"] = commit["tree"]["sha"]
        code, tree, err = gh_json(cwd, "api", "-X", "POST", f"{api}/trees", payload=tree_req)
        if code != 0 or "sha" not in tree:
            raise Fail(f"tree failed: {err.strip()[:200]}")
        code, commit, err = gh_json(cwd, "api", "-X", "POST", f"{api}/commits",
                                    payload={"message": message, "tree": tree["sha"], "parents": [tip] if tip else []})
        if code != 0 or "sha" not in commit:
            raise Fail(f"commit failed: {err.strip()[:200]}")
        if tip:
            code, _, err = gh_json(cwd, "api", "-X", "PATCH", f"{api}/refs/heads/{branch}",
                                   payload={"sha": commit["sha"], "force": False})
        else:
            code, _, err = gh_json(cwd, "api", "-X", "POST", f"{api}/refs",
                                   payload={"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        if code == 0:
            return commit["sha"], url
        if not raced(err):
            raise Fail(f"cannot move {branch}: {err.strip()[:200]}")
    raise Fail(f"{branch} kept moving under {RETRIES} tries")


def task_branch(args):
    """--task-branch, else the task's state.json; the main checkout stays on the base, so HEAD is not it."""
    if args.task_branch:
        return args.task_branch
    try:
        return json.loads((Path(args.task) / "state.json").read_text(encoding="utf-8")).get("task_branch") or ""
    except (OSError, ValueError):
        return ""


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
    report = Path(args.report)
    tbranch = task_branch(args)
    rep = parse_report(report.read_text(encoding="utf-8", errors="replace"), tbranch)
    if rep["result"] != "PASS":
        raise Fail(f"{report.name} is {rep['result'] or 'without a result'}; only the PASS round a push rests on is posted")
    if args.branch.startswith("tempo/"):
        raise Fail("the evidence branch cannot be under tempo/: those are local work branches")
    pushed = ""
    if args.head and not rep["head"]:
        raise Fail(f"{report.name} names no `Branch: <branch> at <commit>` in §1, so the pushed head cannot be checked")
    if args.head and rep["head"] and not args.head.startswith(rep["head"]) and not rep["head"].startswith(args.head):
        qa_tree, head_tree = git_tree(args.repo, rep["head"]), git_tree(args.repo, args.head)
        if not qa_tree or qa_tree != head_tree:
            raise Fail(f"QA checked {rep['head'][:10]}, the pushed head is {args.head[:10]} with another tree: QA again first")
        pushed = args.head
    crit = criteria_text(args.criteria or [])
    joint = report.name.startswith("qa-joint")
    def spellings(path, name):   # as given and resolved: macOS logs /var/... and /private/var/...
        return [(x, name) for x in dict.fromkeys([path.absolute(), path.resolve()])]
    paths = spellings(Path(args.repo), "<repo>")
    if args.worktree_root:
        root = Path(args.worktree_root)
        paths = spellings(root if root.is_absolute() else Path(args.repo) / root, "<worktree>") + paths
    evid = collect(args.task, rep["results"])
    msgs, file_leaks, files, prepared = [], [], [], {}
    for i, rel, p in evid:
        if p is None:
            msgs.append(f"MISSING: qa/{rel}")
            continue
        if rel in prepared:
            continue
        ext = p.suffix.lower()
        data = p.read_bytes()
        text = None if ext in IMAGE else decode(data)
        if ext in IMAGE:
            prepared[rel] = {"kind": "image"}
        elif text is not None:
            text = redact(text, paths)
            file_leaks += leaks(text, f"qa/{rel}")
            prepared[rel] = {"kind": "text", "excerpt": excerpt(text)}
            data = text.encode("utf-8")
        else:
            msgs.append(f"SKIPPED: qa/{rel} (binary: it cannot be redacted, so it is not uploaded)")
            prepared[rel] = {"kind": "skipped", "note": "binary, cannot be redacted"}
            continue
        if len(data) > MAX_UPLOAD:
            msgs.append(f"SKIPPED: qa/{rel} ({len(data) // (1024 * 1024)} MB, over {MAX_UPLOAD // (1024 * 1024)} MB)")
            if prepared[rel]["kind"] == "image":   # a text file keeps its excerpt, without a link
                prepared[rel] = {"kind": "skipped", "note": f"over {MAX_UPLOAD // (1024 * 1024)} MB"}
            continue
        files.append((rel, data))
    if file_leaks:
        print(f"BODY: NIL  UPLOADED: 0  LEAKS: {len(file_leaks)}")
        for m in msgs:
            print(m)
        for line in file_leaks:
            print(f"LEAK: {line}")
        return 3
    base = f"{tbranch or 'task'}{'-joint' if joint else ''}/r{rep['round']}"
    links = {}
    if args.branch and not args.dry_run and files:
        sha, url = upload(args.repo, args.branch, tbranch, [(f"{base}/{rel}", data) for rel, data in files],
                          f"{COMMIT_PREFIX}{tbranch or 'task'} round {rep['round']}")
        for rel, _ in files:
            links[rel] = f"{url}/blob/{sha}/{quote(f'{base}/{rel}')}"
    ctx = (rep, crit, evid, prepared, links, tbranch, joint, paths, pushed)
    body = compose(*ctx)
    if len(body) > BODY_LIMIT:
        body = compose(*ctx, excerpts=False)
    if len(body) > BODY_LIMIT:
        body = body[:BODY_LIMIT] + "\n\n… (cut at GitHub's comment size; every file is on the evidence branch)\n"
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(body, encoding="utf-8")
    found = leaks(body)
    print(f"BODY: {args.out}  UPLOADED: {len(links)}  LEAKS: {len(found)}")
    for m in msgs:
        print(m)
    for line in found:
        print(f"LEAK: {line}")
    return 3 if found else 0


def marker(rep, tbranch, joint):
    key = f"{tbranch}|{'joint' if joint else 'task'}|r{rep['round']}|{rep['head']}"
    return f"<!-- qa-evidence {hashlib.sha1(key.encode()).hexdigest()[:16]} -->"


def compose(rep, crit, evid, prepared, links, tbranch, joint, paths, pushed, excerpts=True):
    def prose(t):
        return quiet(redact(t, paths))
    total = len([r for r in rep["results"] if r["tag"].startswith("AC-")])
    passed = len([r for r in rep["results"] if r["tag"].startswith("AC-") and r["status"] == "PASS"])
    head = f"`{rep['head'][:10]}`" if rep["head"] else "the pushed head"
    if pushed:
        head += f" (the pushed `{pushed[:10]}` has the same tree)"
    title = "Joint QA" if joint else "QA"
    out = [marker(rep, tbranch, joint),
           f"## {title}: PASS, {passed} of {total} criteria (round {rep['round']})",
           "",
           f"Checked on {head}{f' of `{tbranch}`' if tbranch else ''}, in the running product where a criterion "
           "changes behaviour, and by the test that asserts it where it does not.",
           ""]
    env = [prose(e) for e in rep["environment"] if not re.match(r"(?i)data:", e)]
    if env:
        out += ["<details><summary>Environment</summary>", ""] + [f"- {e}" for e in env] + ["", "</details>", ""]
    by_result = {}
    for i, rel, p in evid:
        by_result.setdefault(i, []).append((rel, p))
    for i, r in enumerate(rep["results"]):
        words = crit.get(r["tag"], "")
        method = r.get("Method") or ("by " + r["By"] if r.get("By") else "")
        out.append(f"### {r['tag']}: {r['status']}{f' · {method}' if method else ''}")
        if words:
            out.append(f"> {prose(words)}")
        out.append("")
        if r.get("Steps"):
            out += [f"**Steps:** {prose(r['Steps'])}", ""]
        if r.get("Observed"):
            out += [f"**Observed:** {prose(r['Observed'])}", ""]
        ev_text = EVIDENCE_PATH.sub("", r.get("Evidence", "")).strip(" ,;.")
        if ev_text and ev_text.upper() != "NIL":
            out += [f"**Evidence:** {prose(ev_text)}", ""]
        for rel, p in by_result.get(i, []):
            info = prepared.get(rel, {})
            link = links.get(rel)
            if p is None:
                out.append(f"- `{rel}` (missing)")
            elif info.get("kind") == "image":
                out.append(f"![{r['tag']} {rel}]({link}?raw=true)" if link else f"- Screenshot `{rel}` (not uploaded)")
            elif info.get("kind") == "text":
                if excerpts:
                    label = f'<a href="{link}">{rel}</a>' if link else f"<code>{rel}</code>"
                    out += [f"<details><summary>{label}</summary>", "", "```", info["excerpt"], "```", "", "</details>"]
                else:
                    out.append(f"- [{rel}]({link})" if link else f"- `{rel}`")
            else:
                out.append(f"- `{rel}` (kept local: {info.get('note', 'not uploaded')})")
            out.append("")
        if r.get("Supporting") and r["Supporting"].upper() != "NIL":
            out += [f"Supporting test: {prose(r['Supporting'])}", ""]
    if rep["regression"]:
        out += ["### Regression", ""] + [f"- {prose(x)}" for x in rep["regression"]] + [""]
    return "\n".join(out).rstrip() + "\n"


# ---------- post ----------

def post(args):
    body = Path(args.body).read_text(encoding="utf-8")
    found = leaks(body)
    if found:
        for line in found:
            print(f"LEAK: {line}")
        return 3
    m = re.match(r"<!-- qa-evidence [0-9a-f]+ -->", body)
    if m:
        code, out, err = gh(args.repo, "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{args.pr}/comments",
                            "--jq", f'.[] | select(.body | contains("{m.group(0)}")) | .html_url')
        if code != 0:
            raise Fail(f"cannot read the PR's comments: {err.strip()[:200]}")
        if out.strip():
            print(f"POSTED: already {out.strip().splitlines()[0]}")
            return 0
    code, out, err = gh(args.repo, "pr", "comment", str(args.pr), "--body-file", args.body)
    if code != 0:
        raise Fail(f"gh pr comment failed: {err.strip()[:200]}")
    print(f"POSTED: {out.strip().splitlines()[-1] if out.strip() else ''}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_evidence.py", description="TEMPO QA evidence on the PR")
    sp = p.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("render")
    r.add_argument("--repo", default=".")
    r.add_argument("--task", required=True)
    r.add_argument("--report", required=True)
    r.add_argument("--criteria", action="append")
    r.add_argument("--out", required=True)
    r.add_argument("--branch", default="qa-evidence")
    r.add_argument("--task-branch", default="")
    r.add_argument("--head", default="")
    r.add_argument("--worktree-root", default="")
    r.add_argument("--dry-run", action="store_true")
    o = sp.add_parser("post")
    o.add_argument("--repo", default=".")
    o.add_argument("--pr", required=True)
    o.add_argument("--body", required=True)
    a = p.parse_args(argv)
    try:
        return render(a) if a.cmd == "render" else post(a)
    except (Fail, OSError, ValueError, KeyError) as e:
        print(f"ERROR: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
