#!/usr/bin/env python3
"""TEMPO findings: one findings file from the reviewers' candidates, by script (orchestrator 3.10.4).

  tempo_findings.py merge <task dir> --round r<N>|ci<N>|qa<M> --head SHA [--kind FULL|NARROW] [--prev-head SHA]
                    [--base SHA] [--limit n]

It reads `review/<lens>-<round>.md` of the lenses correctness, security and spec, merges duplicates, gives each finding its owner
from the orders' §3 IN (the slices' orders too), and writes the findings file of the round: findings-rN.md,
findings-ci-N-review.md or findings-qa-M.md. A round with no candidate gets its file too.
  --kind       default: what the raw files say. ci and qa rounds are NARROW.
  --fixes      the findings-r<N>.md whose fix this round reviewed (orchestrator 3.10.6.2): its HIGH findings then count as
               fixed in the audit, unless this round has them again
  --prev-head  the head the fix started from; default for r<N>: the head of the newest earlier findings-r file
  --base       default: the base commit of the task state; --limit: its review limit
A finding blocks when it is HIGH, or MEDIUM with `Blocking: yes`. Everything else goes to §5 Left open and starts no round.
A HIGH candidate needs a second look first: `review/check-<round>.md`, written by one fresh reviewer after the raw files,
holds a line per HIGH candidate, `- <LENS> C-n: HOLDS | FALSE POSITIVE | OUT OF SCOPE | MEDIUM: <why>`.
Prints, last, one of
  NEXT: PASS                     no finding blocks; exit 0
  NEXT: FIX                      a finding blocks; exit 0
  NEXT: PLAN | F-n, <area>; ...  a blocking finding was introduced by the last fix: no second patch; exit 0
  CHECK: <n> HIGH <the candidates> | write <file>     no findings file was written: run the check, then merge again; exit 3
`INCOMPLETE: <file>: <what>` lines and exit 2: a raw file lacks what the merge needs, or holds text the merge cannot
read; or the merged file fails the document checker (it stays beside as `<name>.tmp`). No findings file was written.
Standard library only.
"""
import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "document-standard" / "scripts"))
import check_doc  # noqa: E402

sys.path.insert(0, str(HERE))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_affected  # noqa: E402
import tempo_os  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

SEVERITIES = ("HIGH", "MEDIUM", "LOW")
NEAR = 3  # lines between two candidates on one file that still speak of one place
HEAD = re.compile(r"^###\s+C-(\d+):\s*(HIGH|MEDIUM|LOW)\s*·\s*`([^`]+)`", re.I)
FIELD = re.compile(r"^\s*[-*]\s+(Problem|Introduced|Area|Fix kind|Failure scenario|Blocking|Evidence|Fix direction):[ \t]*(.*)$", re.I)
VERDICT = re.compile(r"^\s*[-*]?\s*[*`]*(CORRECTNESS|SECURITY|SPEC)\s+C-(\d+)[*`]*\s*:\s*[*`]*(HOLDS|FALSE POSITIVE|OUT OF SCOPE|MEDIUM)\b[*`]*\s*[:.,|-]*\s*(.*)$", re.I)
CITED = re.compile(r"`?([\w./@+-]+\.\w+):\d+")
NIL = re.compile(r"^(?:nil|none|n/a)?\.?$", re.I)


class Fail(Exception):
    pass


def nil(text):
    return bool(NIL.match((text or "").strip()))


def place(where):
    """(path, first line, last line) of `path:line`, `path:12-20` or a bare path."""
    m = re.match(r"^(.*?):(\d+)(?:\s*[-–]\s*(\d+))?", where)
    return (m[1], int(m[2]), int(m[3] or m[2])) if m else (where.strip(), None, None)


def candidates(path, lens):
    """The §2 candidates of one raw findings file: dicts with id, severity, where and their fields in lower case. Fail when
    some of its text would be lost."""
    text, quoted = path.read_text(encoding="utf-8", errors="replace"), False
    for line in text.splitlines():
        if check_doc.FENCE_RE.match(line.lstrip()):
            quoted = not quoted
        elif not quoted and re.match(r"##\s+(?!\s|\d+\s|Changes\b)", line):
            raise Fail(f"`{line.strip()[:80]}` is no section of the template: quote text that holds a heading in a ``` fence")
    if quoted:
        raise Fail("a ``` fence is not closed")
    body = tempo_state.section(text, 2)
    if not body.strip():
        raise Fail("§2 is missing or empty: write the candidates, or NIL")
    if lost := check_doc.loose(body.splitlines()):
        raise Fail(f"`{lost[0][1][:80]}` does not stand under a `### C-n: HIGH|MEDIUM|LOW · `path:line`` heading")
    out, field, fence = [], None, False
    for line in body.splitlines():
        if check_doc.FENCE_RE.match(line.lstrip()):
            fence = not fence
        head, m = (None, None) if fence else (HEAD.match(line), FIELD.match(line))
        if head:
            if any(c["id"] == f"{lens} C-{head[1]}" for c in out):
                raise Fail(f"two candidates are numbered C-{head[1]}: give each its own number")
            file, a, b = place(head[3])
            out.append({"id": f"{lens} C-{head[1]}", "lens": lens, "severity": head[2].upper(), "where": head[3], "file": file, "lines": (a, b)})
            field = None
        elif not fence and re.match(r"^###\s", line):
            raise Fail(f"`{line.strip()[:80]}` does not read `### C-n: HIGH|MEDIUM|LOW · `path:line``")
        elif out and m:
            field = m[1].lower()
            out[-1][field] = m[2].strip()
        elif out and field and line.strip():
            out[-1][field] += "\n" + line
    return out


def blocking(c):
    """(yes or no, Breaks, Can't wait) of a candidate's Blocking line."""
    m = re.match(r"(yes|no)\b(.*)$", c.get("blocking", ""), re.I | re.S)
    if not m:
        return None
    breaks = re.search(r"Breaks:\s*(.*?)(?=\.?\s+Can.t wait:|\Z)", m[2], re.S)
    wait = re.search(r"Can.t wait:\s*(.*)\Z", m[2], re.S)
    return m[1].lower(), breaks[1].strip().rstrip(".") if breaks else "NIL", wait[1].strip() if wait else "NIL"


def lacking(c, first):
    """What a candidate must still say, or ''."""
    need = [f for f in ("problem", "failure scenario") if nil(c.get(f))]
    if c["severity"] == "MEDIUM":
        said = blocking(c)
        if not said:
            need.append("blocking")
        elif said[0] == "yes" and (nil(said[1]) or nil(said[2])):
            need.append("Breaks and Can't wait")
    if not first and "introduced" not in c:
        need.append("introduced")
    return ", ".join(need)


def verdicts(d, tag, raw):
    """{candidate id: (verdict, why)} of the HIGH check, {} when a raw file is newer than it. Fail when it says two things of
    one candidate."""
    f = d / "review" / f"check-{tag}.md"
    if not f.is_file() or any(p.stat().st_mtime_ns > f.stat().st_mtime_ns for p in raw):
        return {}
    found = [VERDICT.match(x) for x in f.read_text(encoding="utf-8", errors="replace").splitlines()]
    out = {}
    for m in found:
        if m and m[4].strip():
            name, verdict = f"{m[1].upper()} C-{m[2]}", m[3].upper()
            if out.setdefault(name, (verdict, m[4].strip()))[0] != verdict:
                raise Fail(f"{name} has two verdicts, {out[name][0]} and {verdict}: keep the one that holds")
    return out


def kind_of(c):
    return "READING" if re.match(r"\W*READING\b", c["problem"]) else "DOCS" if re.match(r"\W*DOCS\b", c["problem"]) else ""


def content(text):
    return set(re.findall(r"\w{4,}", text.lower()))


def same(a, b):
    """Two candidates speak of one problem: one file, and lines that meet (two lenses), or the same words."""
    if a["file"] != b["file"] or kind_of(a) != kind_of(b):
        return False
    x, y = content(a["problem"]), content(b["problem"])
    if x and len(x & y) >= 0.6 * len(x | y):
        return True
    (a1, a2), (b1, b2) = a["lines"], b["lines"]
    return a["lens"] != b["lens"] and None not in (a1, b1) and a1 <= b2 + NEAR and b1 <= a2 + NEAR


def orders(d):
    """[(name, text of §3 IN)] of the task's orders and its slices', in order."""
    out = []
    for folder in [d, *sorted((p for p in d.parent.glob(d.name + "-s*") if re.fullmatch(r"-s\d+", p.name[len(d.name):])),
                              key=lambda p: int(p.name.rsplit("-s", 1)[1]))]:
        for p in sorted(folder.glob("wo-*.md")):
            if m := re.fullmatch(r"wo-(\d+)\.md", p.name):
                scope = tempo_state.section(p.read_text(encoding="utf-8", errors="replace"), 3)
                held = re.search(r"^\s*-\s*\**IN\**:(.*?)(?=^\s*-\s*\**(?:OUT|CONTRACTS|RULES|DOCS)\b|\Z)", scope, re.M | re.S)
                out.append((f"WO-{m[1]}" + ("" if folder == d else f" ({folder.name})"), held[1] if held else ""))
    return out


def holds(scope, path):
    """Whether an order's IN names the file, by its path, its folder or a glob."""
    names = re.findall(r"`([^`]+)`", scope) + re.findall(r"[\w./*@+-]*[\w*]/?", re.sub(r"`[^`]*`", " ", scope))
    return any(path == n or (n.endswith("/") and path.startswith(n)) or ("*" in n and tempo_affected.fnmatch_path(path, n))
               for n in (re.sub(r":\d+(?:-\d+)?$", "", x.strip()).removeprefix("./") for x in names) if n)


def owner(finding, wos, docs):
    def of(path):
        return next((name for name, scope in wos if holds(scope, path)), None)

    file = finding["file"]
    if kind_of(finding) != "DOCS":
        return of(file) or "UNASSIGNED"
    if file not in docs:  # every finding on one doc goes to one order
        cited = [p for c in finding["all"] for f in ("problem", "evidence", "failure scenario") for p in CITED.findall(c.get(f, "")) if p != file]
        docs[file] = of(file) or next((o for o in map(of, cited) if o), None) or (wos[0][0] if wos else "UNASSIGNED")
    return docs[file]


def merged(found):
    """Groups of candidates that speak of one problem, each as one finding that keeps the worst of every field."""
    groups = []
    for c in sorted(found, key=lambda c: SEVERITIES.index(c["severity"])):
        home = next((g for g in groups if same(g[0], c)), None)
        groups.append([c]) if home is None else home.append(c)
    out = []
    for g in groups:
        f = {**g[0], "all": g, "lenses": sorted({c["lens"] for c in g})}
        said = [blocking(c) for c in g if c["severity"] != "LOW"]
        yes = next((b for b in said if b and b[0] == "yes" and not nil(b[1])), None)
        if f["severity"] == "HIGH" or yes:
            f["block"] = ("yes", *(yes or ("", "CODE", "it is HIGH"))[1:])
        else:
            f["block"] = ("no", "NIL", "NIL")
        f["fix kind"] = "LOCAL" if kind_of(f) == "DOCS" or all(re.match(r"LOCAL\b", c.get("fix kind", "")) for c in g) else "STATE"
        f["introduced"] = next((c["introduced"] for c in g if re.match(r"\W*INTRODUCED BY\b", c.get("introduced", ""))),
                               next((c["introduced"] for c in g if re.match(r"\W*REPEAT\b", c.get("introduced", ""))), "NIL"))
        out.append(f)
    criterion = lambda f: 0 if re.match(r"\W*(?:AC-|DW-|Done)", f["block"][1]) else 1  # noqa: E731
    return sorted(out, key=lambda f: (SEVERITIES.index(f["severity"]), f["block"][0] != "yes", criterion(f)))


def bullets(path, n):
    """The top-level lines of a section, NIL left out."""
    text = tempo_state.section(path.read_text(encoding="utf-8", errors="replace"), n)
    lines = [re.sub(r"^\s*[-*]\s+", "", x) for x in re.split(r"\n(?=[-*]\s)", text.strip())]
    return [" ".join(x.split()) for x in lines if not nil(x)]


def merge(d, a):
    m = re.fullmatch(r"(r|ci|qa)(\d+)", a.round)
    if not m:
        raise Fail(f"--round {a.round}: r<N>, ci<N> or qa<M>")
    st = tempo_state.read(d)
    if st is None:
        raise Fail(f"{d} is not a task")
    raw = {lens.upper(): p for lens in tempo_state.LENSES if (p := d / "review" / f"{lens}-{a.round}.md").is_file()}
    if not raw:
        raise Fail(f"no review/<lens>-{a.round}.md: no reviewer wrote a file for this round")
    kinds = {k[1].upper() for p in raw.values() if (k := re.search(r"Kind:\s*(FULL|NARROW)", tempo_state.section(p.read_text(encoding="utf-8", errors="replace"), 1)))}
    kind = a.kind or ("NARROW" if m[1] != "r" else kinds.pop() if len(kinds) == 1 else None)
    if not kind:
        raise Fail("the raw files do not agree on FULL or NARROW: pass --kind")
    earlier = [(int(x[1]), p) for p in d.glob("findings-r*.md") if (x := re.fullmatch(r"findings-r(\d+)\.md", p.name)) and int(x[1]) < int(m[2])] if m[1] == "r" else []
    prev = a.prev_head
    if not prev and earlier:
        line = tempo_state.DIFF_LINE.search(tempo_state.section(max(earlier)[1].read_text(encoding="utf-8", errors="replace"), 1))
        prev = line[2] if line else None
    if a.fixes and not (re.fullmatch(r"findings-r\d+\.md", a.fixes) and (d / a.fixes).is_file()):
        raise Fail(f"--fixes {a.fixes}: no findings-r<N>.md of this task")
    if kind == "NARROW" and not prev:
        raise Fail("a NARROW round needs --prev-head: the head its fix started from")
    base = a.base or st.get("base_commit")
    if base in (None, "", "NIL"):
        raise Fail("the state names no base commit: pass --base")
    head = a.head.strip()
    for value in (base, head, prev or head):
        if not re.fullmatch(r"[0-9a-fA-F]{7,64}", value):
            raise Fail(f"{value!r} is not a commit hash")

    found, bad = [], []
    for lens, p in raw.items():
        try:
            mine = candidates(p, lens)
        except Fail as e:
            bad.append(f"INCOMPLETE: {p}: {e}")
            continue
        for c in mine:
            found.append(c)
            if what := lacking(c, first=not prev):
                bad.append(f"INCOMPLETE: {p}: {c['id'].split()[-1]} has no {what}")
    if bad:
        print("\n".join(bad))
        return 2
    try:
        seen, dropped = verdicts(d, a.round, raw.values()), []
    except Fail as e:
        print(f"INCOMPLETE: {d / 'review' / f'check-{a.round}.md'}: {e}")
        return 2
    todo = [c["id"] for c in found if c["severity"] == "HIGH" and c["id"] not in seen]
    if todo:
        print(f"CHECK: {len(todo)} HIGH ({', '.join(todo)}) | write {d / 'review' / f'check-{a.round}.md'}")
        return 3
    for c in [c for c in found if c["severity"] == "HIGH"]:
        verdict, why = seen[c["id"]]
        if verdict == "MEDIUM":
            c["severity"] = "MEDIUM"
            said = blocking(c)
            if not said or nil(said[1]):  # its reviewer named nothing it breaks: it was HIGH, so it still blocks
                c["blocking"] = f"yes. Breaks: CODE. Can't wait: {why}"
        elif verdict != "HOLDS":
            found.remove(c)
            dropped.append(f"- {c['id']}: {verdict}. Reason: {why}")

    wos, docs, findings = orders(d), {}, merged(found)
    L2, left, again = [], [], []
    for n, f in enumerate(findings, 1):
        yes, breaks, wait = f["block"]
        for c in f["all"][1:]:
            dropped.append(f"- {c['id']}: DUPLICATE OF F-{n}. Reason: the same place or the same words in `{f['file']}`")
        problem = f["problem"].rstrip().rstrip(".")
        area = f["file"] if nil(f.get("area")) else f["area"]
        L2 += [f"### F-{n}: {f['severity']} · `{f['where']}` · Lens: {', '.join(f['lenses'])} · Owner: {owner(f, wos, docs)}",
               f"- Problem: {problem}. {f['introduced']}", f"- Area: {area}", f"- Fix kind: {f['fix kind']}", f"- Failure scenario: {f['failure scenario']}",
               f"- Blocking: {yes}. Breaks: {breaks}. Can't wait: {wait}", f"- Evidence: {f.get('evidence') or 'NIL'}",
               f"- Fix direction: {f.get('fix direction') or 'NIL'}",
               *(f"- Also ({c['id']}, `{c['where']}`): {c['problem']} Failure scenario: {c['failure scenario']} Fix direction: {c.get('fix direction') or 'NIL'}" for c in f["all"][1:])]
        if yes == "no":
            left.append(f"- F-{n}: {f['severity']}, not blocking: {problem}")
        elif re.match(r"\W*INTRODUCED BY\b", f["introduced"]):
            again.append(f"F-{n}, {' '.join(area.split())}")
    aside = [f"- SET ASIDE ({lens}): {x}" for lens, p in raw.items() for x in bullets(p, 4)]
    checked = [(lens, x) for lens, p in raw.items() for x in bullets(p, 3)]
    sweep = ["- " + x[len("Sibling:"):].strip() for _, x in checked if x.startswith("Sibling:")]
    areas = "; ".join(dict.fromkeys(" ".join((f["file"] if nil(f.get("area")) else f["area"]).split()) for f in findings if f["introduced"].lstrip(" *`").startswith("INTRODUCED BY")))
    blocks = [f for f in findings if f["block"][0] == "yes"]
    name = {"r": f"findings-r{m[2]}.md", "ci": f"findings-ci-{m[2]}-review.md", "qa": f"findings-qa-{m[2]}.md"}[m[1]]
    text = "\n".join([
        f"# Findings: {d.name} / R{m[2]}" if m[1] == "r" else f"# Findings: {d.name} / {a.round.upper()}",
        f"Inputs: {', '.join('review/' + p.name for p in raw.values())} · Issued by: tempo_findings.py", "",
        "## 1 Scope", f"- Round: {m[2]} of {a.limit or st['counters'].get('review_limit')}. Kind: {kind}", f"- Lenses: {', '.join(raw)}",
        f"- Diff: {base}..{head}", f"- Fix diff: {f'{prev}..{head}' if prev else 'NIL'}", *([f"- Fixes: {a.fixes}"] if a.fixes else []), "",
        "## 2 Confirmed findings", *(L2 or ["- NIL"]), "", "## 3 Dropped findings", *(dropped or ["- NIL"]), "",
        "## 4 Sibling sweep", *(sweep or ["- NIL"]), "", "## 5 Left open", *([*left, *aside] or ["- NIL"]), "",
        "## 6 Result", f"- {'FAIL' if blocks else 'PASS'}", f"- Introduced findings: {sum(f['introduced'].lstrip(' *`').startswith('INTRODUCED BY') for f in findings)}. Areas: {areas or 'NIL'}",
        *(f"- Checked and clean ({lens}): {x}" for lens, x in checked if not x.startswith("Sibling:"))]) + "\n"
    out = d / name
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    faults, _ = check_doc.check_file(str(tmp), check_doc.load_templates())
    if faults:
        print("\n".join(f"INCOMPLETE: {x}" for x in faults))
        return 2
    tempo_os.replace(tmp, out)
    count = {s: sum(f["severity"] == s for f in findings) for s in SEVERITIES}
    print(f"FINDINGS: {out}  CHECK: PASS")
    print(f"RESULT: {'FAIL' if blocks else 'PASS'}  CONFIRMED: {len(findings)} ({', '.join(f'{s} {n}' for s, n in count.items())})  "
          f"BLOCKING: {len(blocks)}  DROPPED: {len(dropped)}  SET-ASIDE: {len(aside)}")
    print(f"NEXT: PLAN | {'; '.join(again)}" if again else "NEXT: FIX" if blocks else "NEXT: PASS")
    return 0


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    m = sp.add_parser("merge")
    m.add_argument("dir")
    m.add_argument("--round", required=True)
    m.add_argument("--head", required=True)
    m.add_argument("--kind", choices=["FULL", "NARROW"])
    m.add_argument("--prev-head")
    m.add_argument("--fixes")
    m.add_argument("--base")
    m.add_argument("--limit", type=int)
    a = p.parse_args(argv)
    try:
        return merge(Path(a.dir).resolve(), a)
    except (Fail, OSError) as e:
        print(f"tempo_findings: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
