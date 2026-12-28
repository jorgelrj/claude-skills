#!/usr/bin/env python3
"""TEMPO audit: the checks before GATE-PR that need no judgement, read from the task folder and git (orchestrator 3.12).

  tempo_audit.py <task dir> --head SHA --base SHA [--repo R] [--cfg CMD] [--order-check] [--docs-update on|off] [--docs-local]

It runs checks 3 to 6 of the verifier's mode AUDIT and says whether the verifier is needed at all. Read-only.
  3 QA       the newest qa-rN.md passes the document checker with Result PASS, a result for every criterion, every criterion proven by a test alone
             reads `Live: NONE` in its source, and the tree QA saw is the head's, or the move since is doc-only
             (`<cfg> bars` prints BARS: NONE), or stamp-moves.txt leads through it (base updates that touched no criterion)
  4 repro    with a repro.md: tempo_repro.py check passes at the head
  5 docs     each Spec §10 item (no Spec: each order's DOCS line) is at the head
  6 reviews  `tempo_state.py reviews` prints REVIEWS: OK
Checks 1 and 2 judge decisions and escalations, which a script cannot: any decision, accepted mismatch or escalation
sends the audit to the verifier. So does a workspace or split task, and every check that does not clearly pass.
Prints `CHECK <n>: PASS | <what>` or `CHECK <n>: UNCLEAR | <why>` per check, then one of
  AUDIT: PASS                       every check passed and there is nothing to judge; exit 0
  AUDIT: VERIFIER | <reasons>       call the verifier in mode AUDIT; its reply is the audit; exit 3
It never prints FAIL: only the verifier fails an audit, so a slip in a document's format cannot stop a run.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "document-standard" / "scripts"))
import check_doc  # noqa: E402

sys.path.insert(0, str(HERE))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_evidence  # noqa: E402
import tempo_os  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")


class Unclear(Exception):
    """The check did not clearly pass: the verifier looks."""


def read(path):
    return Path(path).read_text(encoding="utf-8")


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise Unclear(f"git {' '.join(args[:3])}: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else 'failed'}")
    return r.stdout.strip()


def section(text, n):
    m = re.search(rf"^##\s+{n}\s+.*?$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def newest(d, pattern):
    """The numbered document with the highest number."""
    found = [(int(m.group(1)), p) for p in d.iterdir() for m in [re.fullmatch(pattern, p.name)] if m]
    return max(found)[1] if found else None


def criteria(d):
    """(every AC tag the task defines, those whose criterion reads `Live: NONE` in every document that defines it)."""
    seen = {}
    for p in [d / "spec.md", d / "repro.md", *sorted(d.glob("wo-*.md"))]:
        tag = None
        for line in read(p).splitlines() if p.exists() else []:
            m = check_doc.AC_DEF_RE.match(line)
            if m:
                tag = m.group(1)
                seen.setdefault((p.name, tag), []).append(line)
            elif tag and line.startswith((" ", "\t")):
                seen[(p.name, tag)].append(line)
            else:
                tag = None
    tags = {}
    for (_, tag), lines in seen.items():
        tags.setdefault(tag, []).append(bool(re.search(r"\bLive:\s*NONE\b", "\n".join(lines))))
    return set(tags), {t for t, v in tags.items() if all(v)}


def qa_head(text):
    """The commit a QA report's §1 says it checked, or None."""
    m = re.search(r"^\s*-\s*Branch:.*?\bat\s+`?([0-9a-f]{7,40})\b", section(text, 1), re.M)
    return m.group(1) if m else None


def check_qa(d, repo, a):
    qa = newest(d, r"qa-r(\d+)\.md")
    if not qa:
        raise Unclear("no qa-rN.md")
    findings, legacy = check_doc.check_file(str(qa), check_doc.load_templates())
    if findings or legacy:
        raise Unclear(f"{qa.name}: " + (findings[0].split(": ", 1)[-1] if findings else "an old layout"))
    text = read(qa)
    if not re.match(r"[-*\s]*PASS\b", section(text, 6)):
        raise Unclear(f"{qa.name}: Result is not PASS")
    tags, none = criteria(d)
    results = [check_doc.QA_LINE_RE.match(x) for x in section(text, 3).splitlines()]
    if left := sorted(tags - {m.group(1) for m in results if m}):
        raise Unclear(f"{qa.name}: no result for {', '.join(left)}")
    for m in filter(None, results):
        if m.group(2) != "PASS":
            raise Unclear(f"{qa.name}: {m.group(1)} is {m.group(2)}")
        if re.search(r"Method:\s+TEST\b", m.group(0)) and m.group(1) not in none:
            raise Unclear(f"{qa.name}: {m.group(1)} is proven by a test, and its criterion does not read Live: NONE")
    seen = qa_head(text)
    if not seen:
        raise Unclear(f"{qa.name}: §1 names no head")
    tree = git(repo, "rev-parse", f"{a.head}^{{tree}}")
    if git(repo, "rev-parse", f"{seen}^{{tree}}") == tree:
        return f"{qa.name} PASS on the head's tree"
    if tempo_evidence.stamp_moved(str(repo), d / "stamp-moves.txt", seen, tree):
        return f"{qa.name} PASS, and only base updates that touched no criterion since"
    paths = git(repo, "diff", "--name-only", "--no-renames", f"{seen}..{a.head}").splitlines()
    if not a.cfg:
        raise Unclear(f"the tree moved since {qa.name}, and no --cfg says whether only docs did")
    r = subprocess.run([*tempo_os.split(a.cfg), "bars", "--repo", str(repo), "--paths", *paths], capture_output=True, text=True)
    if r.returncode or not re.search(r"^BARS: NONE\b", r.stdout, re.M):
        raise Unclear(f"code moved since {qa.name}: {', '.join(paths[:5])}")
    return f"{qa.name} PASS, and only docs moved since"


def check_repro(d, repo, a):
    p = d / "repro.md"
    if not p.exists():
        if "BUG" in str(state(d).get("flow", "")):
            raise Unclear("a bug task with no repro.md")
        return "no reproduction test in this flow"
    body = section(read(p), 2)

    def field(name):
        m = re.search(rf"^\s*-\s*{name}:[ \t]*(.*)$", body, re.M)
        return m.group(1).strip() if m else ""

    if not field("Test file"):
        raise Unclear("repro.md §2 names no Test file")
    r = subprocess.run([sys.executable, str(HERE / "tempo_repro.py"), "check", "--repo", str(repo), "--ref", a.head,
                        "--file", field("Test file").strip("`"), "--name", field("Test name") or "NIL",
                        "--source-hash", field("Test source") or "NIL", "--blob", field("Test blob") or "NIL"],
                       capture_output=True, text=True)
    line = (r.stdout.strip() or r.stderr.strip() or "no output").splitlines()[0]
    if r.returncode or not line.startswith("PASS"):
        raise Unclear(line)
    return line


def doc_items(d):
    """[(UPDATE or ADR, path)] the plan promised; raises when a line that is not NIL holds none."""
    spec = d / "spec.md"
    if spec.exists() and section(read(spec), 10):
        texts = [("spec.md §10", section(read(spec), 10))]
    else:
        texts = [(p.name, m.group(1)) for p in sorted(d.glob("wo-*.md"))
                 for m in re.finditer(r"^\s*-\s*DOCS:(.*?)(?=^\s*-\s*(?!ADR\b)[A-Z]{3,}:|^#|\Z)", read(p), re.M | re.S)]
    items = []
    for where, text in texts:
        if re.match(r"[-\s]*NIL\b", text):
            continue
        found = re.findall(r"\b(Update|ADR)\b(?:\s*\([^)]*\))?:\s*`([^`]+)`", text)
        lines = [x for x in text.splitlines() if re.match(r"\s*-\s*(?:Update|ADR)\b", x)]
        if not found or len(found) < len(lines):
            raise Unclear(f"{where}: a docs line could not be read")
        items += [(k.upper(), p) for k, p in found]
    return list(dict.fromkeys(items))


def slug(path):
    return re.sub(r"^(?:\d{4}-\d{2}-\d{2}|\d+)-", "", path.rsplit("/", 1)[-1])


def check_docs(d, repo, a):
    if a.docs_update == "off":
        return "docs.update off"
    items = doc_items(d)
    if not items:
        return "no doc change was planned"
    if a.docs_local:
        raise Unclear("planned docs are staged in a local home")
    changed = set(git(repo, "-c", "core.quotePath=false", "diff", "--name-only", f"{a.base}..{a.head}").splitlines())
    for kind, path in items:
        if kind == "UPDATE" and path not in changed:
            raise Unclear(f"{path} was planned and is not in the diff")
        if kind == "ADR":
            folder = path.rsplit("/", 1)[0] + "/" if "/" in path else "."
            names = git(repo, "-c", "core.quotePath=false", "ls-tree", "--name-only", a.head, folder).splitlines()
            if slug(path) not in {slug(n) for n in names}:
                raise Unclear(f"{path} was planned and no ADR of that name is at the head")
    return f"{len(items)} planned doc changes are in"


def check_reviews(d, repo, a):
    r = subprocess.run([sys.executable, str(HERE / "tempo_state.py"), "--no-import", "reviews", str(d), "--head", a.head, "--repo", str(repo),
                        *(["--order-check"] if a.order_check else [])], capture_output=True, text=True)
    lines = r.stdout.strip().splitlines()
    if r.returncode or not lines or lines[-1] != "REVIEWS: OK":
        raise Unclear("; ".join(lines[:4]) or r.stderr.strip()[-200:] or "reviews printed nothing")
    notes = [x for x in lines if x.startswith("NOTE:")]
    return "every owed lens ran" + ("; " + "; ".join(notes) if notes else "")


def state(d):
    found = tempo_state.read(d)
    if found is None:
        raise Unclear(f"task state: {d} holds no task")
    return found


def to_judge(d):
    """What only the verifier can judge (checks 1 and 2, and tasks made of several)."""
    out, st = [], state(d)
    if st.get("parent") or st.get("flow") == "WORKSPACE":
        out.append("a workspace or split task")
    if any(re.fullmatch(re.escape(d.name) + r"-s\d+", p.name) for p in d.parent.iterdir()):
        out.append("a split task")
    if st.get("decisions") or st.get("audit_accepts"):
        out.append("decisions to judge")
    elif (d / "decisions.md").exists():
        out.append("a decisions.md the state does not explain")
    escs = sorted(p.name for p in d.glob("esc-*.md"))
    if escs:
        out.append(f"escalations to judge ({', '.join(escs)})")
    return out


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--head", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--repo")
    p.add_argument("--cfg")
    p.add_argument("--order-check", action="store_true")
    p.add_argument("--docs-update", choices=["on", "off"], default="on")
    p.add_argument("--docs-local", action="store_true")
    a = p.parse_args(argv)
    d = Path(a.dir).resolve()
    repo = Path(a.repo) if a.repo else d.parent.parent
    reasons = []
    try:
        reasons += to_judge(d)
    except (Unclear, OSError) as e:
        reasons.append(str(e))
    for n, check in ((3, check_qa), (4, check_repro), (5, check_docs), (6, check_reviews)):
        try:
            print(f"CHECK {n}: PASS | {check(d, repo, a)}")
        except (Unclear, OSError, ValueError) as e:
            print(f"CHECK {n}: UNCLEAR | {e}")
            reasons.append(f"check {n}")
    if reasons:
        print(f"AUDIT: VERIFIER | {'; '.join(reasons)}")
        return 3
    print("AUDIT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
