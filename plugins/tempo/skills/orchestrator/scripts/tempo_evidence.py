#!/usr/bin/env python3
"""TEMPO QA evidence: put the QA report a push rests on into its PR, screenshots and responses included.

Used by SHIP (orchestrator 3.12) once the PR is open, after every later push a QA round checked (3.10.7, 3.12.1),
and by a workspace task's joint QA (6.8). A reviewer reads, in one PR comment, each criterion: what was done, what
was seen, the screenshot inline, the saved response or log, and the regression run.

Usage: tempo_evidence.py <command> --repo DIR ...
  render  --task DIR --report FILE [--criteria FILE ...] --out FILE [--branch NAME] [--task-branch B] [--dry-run]
                    read the QA report (qa-rN.md or qa-joint-rN.md; it must be PASS) and the evidence files its
                    criteria cite under <task>/qa/, upload them to the evidence branch NAME of the PR's repo
                    (default qa-evidence; "" uploads nothing and names the files only), and write the comment
                    body to FILE. --criteria takes the files that hold the criteria text (spec.md, repro.md,
                    wo-01.md, plan.md, task.md for DW-n). Text evidence (responses, logs, test output) is
                    redacted before it leaves (Authorization, Cookie, tokens, passwords, keys, credentials in
                    URLs, this machine's home path) and shown as an excerpt. The task branch names the folder
                    and the comment: --task-branch, else `task_branch` in <task>/state.json. Prints:
                      BODY: <FILE>  UPLOADED: <n>  LEAKS: <n>
                      MISSING: <cited path>        a cited evidence file that does not exist
                      SKIPPED: <path> (<why>)      not uploaded (too large, a link it cannot hold)
                      LEAK: <line>                 a line still naming a local id, WO-/ESC- or a .tempo/ path
                      ERROR: <why>                 nothing written (exit 2): a FAIL report, gh failed
                    Exit 3 when any LEAK line printed: rewrite those lines in FILE, then post.
                    --dry-run uploads nothing and links nothing; the body names the files.
  post    --pr N --body FILE
                    post FILE as a PR comment with `gh pr comment N --body-file FILE`, unless the PR already
                    has a comment with the same marker (the round and head the body was rendered for, so a
                    resume never posts twice). Refuses a body with a LEAK line (exit 3). Prints
                      POSTED: <url>  |  POSTED: already <url>  |  LEAK: <line>  |  ERROR: <why>

Upload. The files go to `<branch>/<task branch>/r<N>/` on the evidence branch, an orphan branch with no workflows,
through the GitHub git data API (`gh api .../git/blobs|trees|commits|refs`): nothing is fetched or written in the
local checkout, and no `git push` runs. The branch is moved forward only (never forced); when another task moved
it first, the commit is made again on the new tip, up to 5 times. Links pin the commit
(`<repo url>/blob/<commit>/<path>?raw=true`), so they keep working after later uploads; GitHub shows them to
whoever can read the repo, a private one included.

Standard library only, plus `gh`.
"""
import argparse
import base64
import hashlib
import json
import os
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
TEXT = {".txt", ".json", ".log", ".md", ".html", ".xml", ".csv", ".yaml", ".yml"}
MAX_UPLOAD = 25 * 1024 * 1024       # GitHub refuses blobs past 100 MB and warns past 50 MB
EXCERPT_LINES = 40
EXCERPT_CHARS = 4000
BODY_LIMIT = 60000                  # a GitHub comment holds 65536 characters
RETRIES = 5
LABELS = ("Method", "By", "Steps", "Observed", "Evidence", "Supporting")
RESULT_LINE = re.compile(r"^((?:AC|DW)-\d+[a-z]?):\s*(PASS|FAIL|BLOCKED|STAGE)\b\.?\s*(.*)$", re.S)
EVIDENCE_PATH = re.compile(r"qa/[\w./@+%=-]+")
LEAKS = [
    (re.compile(r"\.tempo/"), ".tempo/ path"),
    (re.compile(r"\bT-\d{3,}\b"), "local task id"),
    (re.compile(r"\bWO-\d+\b"), "work order id"),
    (re.compile(r"\bESC-\d+\b"), "escalation id"),
]
SECRET_KEY = r"[A-Za-z0-9_.-]*(?:passw(?:or)?d|secret|token|api[_-]?key|apikey|private[_-]?key|credential|session[_-]?id|signature)[A-Za-z0-9_.-]*"
REDACTIONS = [
    # headers
    (re.compile(r"(?im)^((?:>\s*|<\s*)?(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-auth-token|x-csrf-token|x-xsrf-token)\s*:\s*).+$"), r"\1<redacted>"),
    (re.compile(r"(?i)(-H\s+['\"]?(?:authorization|cookie|x-api-key|x-auth-token)\s*:\s*)[^'\"\n]+"), r"\1<redacted>"),
    (re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 <redacted>"),
    # credentials in URLs
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1<redacted>@"),
    # JSON "key": "value" and key=value / key: value
    (re.compile(r'(?i)("' + SECRET_KEY + r'"\s*:\s*)"(?:[^"\\]|\\.)*"'), r'\1"<redacted>"'),
    (re.compile(r"(?i)(\b" + SECRET_KEY + r"\s*[=:]\s*)(?![<\s])[^\s&,;'\"]+"), r"\1<redacted>"),
    # JWTs and well-known token shapes
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "<redacted-jwt>"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"), "<redacted>"),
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


def parse_report(text):
    s = sections(text)
    title = text.splitlines()[0] if text else ""
    rnd = re.search(r"/\s*R(\d+)", title)
    scope = " ".join(s.get(1, []))
    head = re.search(r"\bat\s+([0-9a-f]{7,40})\b", scope)
    result = " ".join(s.get(6, []))
    results = []
    for item in s.get(3, []):
        m = RESULT_LINE.match(item)
        if m:
            results.append({"tag": m.group(1), "status": m.group(2), **fields(m.group(3))})
    return {
        "round": int(rnd.group(1)) if rnd else 1,
        "head": head.group(1) if head else "",
        "scope": s.get(1, []),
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
            text = Path(f).read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            m = re.match(r"^\s*-\s*\[((?:AC)-\d+[a-z]?)\]\s*(.+)$", line) or re.match(r"^\s*-\s*((?:DW)-\d+):\s*(.+)$", line)
            if m and m.group(1) not in out:
                words = re.split(r"\s+(?:Test|Live|Design):\s", m.group(2), maxsplit=1)[0].strip()
                if "{{" not in words:
                    out[m.group(1)] = words
    return out


# ---------- redaction and leaks ----------

def redact(text):
    for pat, repl in REDACTIONS:
        text = pat.sub(repl, text)
    home = str(Path.home())
    if len(home) > 1:
        text = text.replace(home, "~")
    return text


def leaks(text):
    out = []
    for line in text.splitlines():
        for pat, why in LEAKS:
            if pat.search(line):
                out.append(f"{line.strip()[:200]}  ({why})")
                break
    return out


# ---------- gh ----------

def gh(cwd, *args, stdin=None):
    try:
        r = subprocess.run(["gh", *args], cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        raise Fail("gh is not installed")
    return r.returncode, r.stdout, r.stderr


def gh_json(cwd, *args, payload=None):
    code, out, err = gh(cwd, *args, *(["--input", "-"] if payload is not None else []),
                        stdin=json.dumps(payload) if payload is not None else None)
    return code, (json.loads(out) if out.strip().startswith(("{", "[")) else {}), err


def repo_info(cwd):
    code, data, err = gh_json(cwd, "repo", "view", "--json", "nameWithOwner,url")
    if code != 0 or not data.get("nameWithOwner"):
        raise Fail(f"gh repo view failed: {err.strip() or 'no repo'}")
    return data["nameWithOwner"], data["url"].rstrip("/")


def upload(cwd, branch, files, message):
    """files: [(path in the branch, bytes)]. Returns (commit sha, repo url). Moves the branch forward only."""
    repo, url = repo_info(cwd)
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
        if "422" not in err and "fast forward" not in err.lower() and "already exists" not in err.lower():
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
    return cut.replace("```", "``​`") + ("\n…" if more else "")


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
    rep = parse_report(report.read_text(encoding="utf-8"))
    if rep["result"] != "PASS":
        raise Fail(f"{report.name} is {rep['result'] or 'without a result'}; only the PASS round a push rests on is posted")
    crit = criteria_text(args.criteria or [])
    tbranch = task_branch(args)
    joint = report.name.startswith("qa-joint")
    evid = collect(args.task, rep["results"])
    msgs, files, prepared = [], [], {}
    for i, rel, p in evid:
        if p is None:
            msgs.append(f"MISSING: qa/{rel}")
            continue
        if rel in prepared:
            continue
        ext = p.suffix.lower()
        data = p.read_bytes()
        if ext in TEXT or ext not in IMAGE and _is_text(data):
            text = redact(data.decode("utf-8", errors="replace"))
            prepared[rel] = {"kind": "text", "excerpt": excerpt(text)}
            data = text.encode("utf-8")
        else:
            prepared[rel] = {"kind": "image" if ext in IMAGE else "file"}
        if len(data) > MAX_UPLOAD:
            msgs.append(f"SKIPPED: qa/{rel} ({len(data) // (1024 * 1024)} MB, over {MAX_UPLOAD // (1024 * 1024)} MB)")
            prepared[rel]["skipped"] = True
            continue
        files.append((rel, data))
    base = f"{tbranch or 'task'}{'-joint' if joint else ''}/r{rep['round']}"
    links = {}
    if args.branch and not args.dry_run and files:
        if args.branch.startswith("tempo/"):
            raise Fail("the evidence branch cannot be under tempo/: those are local work branches")
        sha, url = upload(args.repo, args.branch, [(f"{base}/{rel}", data) for rel, data in files],
                          f"QA evidence: {tbranch or 'task'} round {rep['round']}")
        for rel, _ in files:
            path = quote(f"{base}/{rel}")
            links[rel] = f"{url}/blob/{sha}/{path}"
    body = compose(rep, crit, evid, prepared, links, tbranch, joint)
    if len(body) > BODY_LIMIT:
        body = compose(rep, crit, evid, prepared, links, tbranch, joint, excerpts=False)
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


def _is_text(data):
    try:
        data[:4096].decode("utf-8")
        return b"\x00" not in data[:4096]
    except UnicodeDecodeError:
        return False


def marker(rep, tbranch, joint):
    key = f"{tbranch}|{'joint' if joint else 'task'}|r{rep['round']}|{rep['head']}"
    return f"<!-- qa-evidence {hashlib.sha1(key.encode()).hexdigest()[:16]} -->"


def compose(rep, crit, evid, prepared, links, tbranch, joint, excerpts=True):
    total = len([r for r in rep["results"] if r["tag"].startswith("AC-")])
    passed = len([r for r in rep["results"] if r["tag"].startswith("AC-") and r["status"] == "PASS"])
    head = rep["head"][:10] or "the pushed head"
    title = "Joint QA" if joint else "QA"
    out = [marker(rep, tbranch, joint),
           f"## {title}: PASS, {passed} of {total} criteria (round {rep['round']})",
           "",
           f"Checked on `{head}`{f' of `{tbranch}`' if tbranch else ''}, in the running product where a criterion "
           "changes behaviour, and by the test that asserts it where it does not.",
           ""]
    env = [redact(e) for e in rep["environment"] if not re.match(r"(?i)data:", e)]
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
            out.append(f"> {redact(words)}")
        out.append("")
        if r.get("Steps"):
            out.append(f"**Steps:** {redact(r['Steps'])}")
            out.append("")
        if r.get("Observed"):
            out.append(f"**Observed:** {redact(r['Observed'])}")
            out.append("")
        ev_text = EVIDENCE_PATH.sub("", r.get("Evidence", "")).strip(" ,;.")
        if ev_text and ev_text.upper() != "NIL":
            out.append(f"**Evidence:** {redact(ev_text)}")
            out.append("")
        for rel, p in by_result.get(i, []):
            name = rel
            info = prepared.get(rel, {})
            link = links.get(rel)
            if p is None:
                out.append(f"- `{name}` (missing)")
            elif info.get("kind") == "image":
                out.append(f"![{r['tag']} {name}]({link}?raw=true)" if link else f"- Screenshot `{name}` (not uploaded)")
            elif info.get("kind") == "text":
                if excerpts:
                    label = f'<a href="{link}">{name}</a>' if link else f"<code>{name}</code>"
                    out += [f"<details><summary>{label}</summary>", "", "```", info["excerpt"], "```", "", "</details>"]
                else:
                    out.append(f"- [{name}]({link})" if link else f"- `{name}`")
            else:
                out.append(f"- [{name}]({link}?raw=true)" if link else f"- `{name}`")
            out.append("")
        if r.get("Supporting") and r["Supporting"].upper() != "NIL":
            out.append(f"Supporting test: {redact(r['Supporting'])}")
            out.append("")
    if rep["regression"]:
        out += ["### Regression", ""] + [f"- {redact(x)}" for x in rep["regression"]] + [""]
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
        code, data, err = gh_json(args.repo, "pr", "view", str(args.pr), "--json", "comments")
        if code != 0:
            raise Fail(f"gh pr view failed: {err.strip()[:200]}")
        for c in data.get("comments", []):
            if m.group(0) in c.get("body", ""):
                print(f"POSTED: already {c.get('url', '')}")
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
    r.add_argument("--dry-run", action="store_true")
    o = sp.add_parser("post")
    o.add_argument("--repo", default=".")
    o.add_argument("--pr", required=True)
    o.add_argument("--body", required=True)
    a = p.parse_args(argv)
    try:
        return render(a) if a.cmd == "render" else post(a)
    except Fail as e:
        print(f"ERROR: {e}")
        return 2
    except OSError as e:
        print(f"ERROR: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
