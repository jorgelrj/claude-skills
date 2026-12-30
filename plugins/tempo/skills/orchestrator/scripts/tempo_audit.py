#!/usr/bin/env python3
"""TEMPO audit: the audit right after QA PASS, before a PR opens and before each later push (orchestrator 3.11, 3.12, 6.8).

  tempo_audit.py <task dir> --head SHA --base SHA [--repo R] [--cfg CMD] [--order-check] [--docs-update on|off] [--docs-local]
  tempo_audit.py <workspace task dir> --child <child task dir>=<pushed head> [--child ...]

Read-only: it reads the task state, the task folder and git. The checks:
  1 decisions    every autopilot decision was TEMPO's to take: its source file exists, `tempo_asks.py critical` lets it pass,
                 and the choice is the recommended one; or Jorge answered it later (SUPERSEDED)
  2 escalations  every esc-N.md has an answer that settles it
  3 QA           the newest qa-rN.md (workspace: qa-joint-rN.md) passes the document checker with Result PASS and a PASS for
                 every criterion, one proven by a test alone reads `Live: NONE` in its source, and the tree QA saw is the
                 head's, or the move since is doc-only (`<cfg> bars` prints BARS: NONE), or stamp-moves.txt leads through it
  4 repro        bug flow: tempo_repro.py check passes at the head
  5 docs         each Spec §10 item (no Spec: each order's DOCS line) is at the head, staged (a local docs home), or a known
                 risk in pr.md §5
  6 reviews      every lens the task owes ran, and on this head (`tempo_state.py reviews`); a HIGH finding of the newest
                 round has Jorge's answer: an answered GATE-PR, a known risk line in pr.md §5 or spec.md §1 that names the
                 finding and `Jorge's answer`, or his accept of check 6
  7 lane         only for a task in the fast lane: the change keeps that lane's limits at this head (`tempo_lane.py`)
Checks 1 and 2 also read the folders whose decisions the PR carries: a split task's slices, a child's workspace parent.
A workspace runs 3 to 6 per --child, with that repo's own docs and order_check settings. What Jorge accepted passes
(`decide --accept-audit`, `decide --supersede`). Prints `CHECK <n>: PASS|FAIL | <what>` per check, then
  MISMATCH: <1-7> | <what> | <absolute file>    a result, a decision or evidence is wrong
  FORM: <absolute file> | <what>                only a document's form is: correct the form, never a result
  NOTE: <what>                                  from the review audit
and last one of
  AUDIT: PASS    exit 0
  AUDIT: FAIL    exit 3, with `AUTOPILOT: ACCEPT-6` or `AUTOPILOT: ASK | <why>` before it when it is no workspace or child
  AUDIT: FORM    exit 4: there are only FORM lines
"""
import argparse
import json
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
import tempo_asks  # noqa: E402
import tempo_evidence  # noqa: E402
import tempo_lane  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")


DOCS = HERE.parents[1] / "docs" / "scripts" / "tempo_docs.py"
# check_doc rules that say how a document is written, not what it found
FORM_RULES = {"SHAPE", "TITLE", "SECTION", "ORDER", "PLACEHOLDER", "EMPTY", "TAG"}


class Wrong(Exception):
    """A mismatch: what, and the file that holds it (None: the task folder)."""

    def __init__(self, what, file=None):
        super().__init__(what)
        self.file = file


class Form(Wrong):
    """Only the form of the document is wrong."""


class Several(Exception):
    """Several mismatches of one check."""

    def __init__(self, found):
        super().__init__("; ".join(map(str, found)))
        self.found = found


def read(path):
    return Path(path).read_text(encoding="utf-8")


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise Wrong(f"git {' '.join(args[:3])}: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else 'failed'}")
    return r.stdout.strip()


def section(text, n):
    return tempo_state.section(text, n).strip()


def newest(d, pattern):
    """The numbered document with the highest number."""
    found = [(int(m.group(1)), p) for p in d.iterdir() for m in [re.fullmatch(pattern, p.name)] if m]
    return max(found)[1] if found else None


def criteria(d, joint=False):
    """(every AC tag the task defines and still owes, those whose criterion reads `Live: NONE` in every document that defines
    it). `joint`: the end-to-end ones of plan.md §9; each slice's own QA proves the criteria of §3."""
    seen, gone = {}, tempo_state.dropped(d)
    for p in [d / "plan.md"] if joint else [d / "spec.md", d / "repro.md", *sorted(d.glob("wo-*.md"))]:
        tag, text = None, read(p) if p.exists() else ""
        for line in (section(text, 9) if joint else text).splitlines():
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
        if tag in gone:
            continue
        tags.setdefault(tag, []).append(bool(re.search(r"\bLive:\s*NONE\b", "\n".join(lines))))
    return set(tags), {t for t, v in tags.items() if all(v)}


def qa_heads(text):
    """The commits a QA report's §1 says it checked: one, or one per repo of a joint report (`- <repo>: Branch: ...`)."""
    return re.findall(r"^\s*-\s*(?:[^:\n]+:\s*)?Branch:.*?\bat\s+`?([0-9a-f]{7,40})\b", section(text, 1), re.M)


def qa_head(text):
    """The commit a task's own QA report says it checked, or None."""
    return (qa_heads(text) or [None])[0]


def state(d):
    found = tempo_state.read(d)
    if found is None:
        raise Wrong(f"task state: {d} holds no task")
    return found


def accepted(t, check):
    """The hashes at which this check was accepted, by the task or its workspace parent."""
    return {str(e.get("hash", "")).lower() for _, st in tempo_state.accept_sources(t.d, state(t.d), t.accepts)
            for e in st.get("audit_accepts") or [] if e.get("check") == check}


def doc_only(t, paths):
    """Whether `<cfg> bars` calls a change of these paths no code."""
    if not paths:
        return True
    if not t.cfg:
        return bool(tempo_state.no_bars(t.repo, paths))
    r = subprocess.run([*tempo_os.split(t.cfg), "bars", "--repo", str(t.repo), "--paths", *paths], capture_output=True, text=True)
    return not r.returncode and bool(re.search(r"^BARS: NONE\b", r.stdout, re.M))


def moved_paths(t, since):
    return git(t.repo, "-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{since}..{t.head}").splitlines()


# ---------- checks 1 and 2 ----------

def folders(d):
    """The folders whose decisions this PR carries (orchestrator 3.12): the task's, its slices', a child's workspace parent's."""
    out = [d, *sorted(p for p in d.parent.iterdir() if re.fullmatch(re.escape(d.name) + r"-s\d+", p.name) and tempo_state.is_task(p))]
    return out + [Path(f).resolve() for f, _ in tempo_state.accept_sources(d, state(d))[1:]]


def older(st):
    """Whether a task started before the rules of this version: it finishes with the checks it started with."""
    return int(st.get("flow_rules") or 1) < 2


SOURCE = re.compile(r"\b((?:esc-\d+|spec|plan|task)\.md)\b")


def judge(d, n, e, accepts, old=False):
    """Why decision D-n was not TEMPO's to take, else None. `old`: the task is from before the `Critical:` line."""
    kind, question, choice, source = (str(e.get(k) or "") for k in ("kind", "question", "choice", "from"))
    kind = kind.upper()
    if e.get("superseded"):
        return None
    if "NEEDS-JORGE" in f"{question} {choice}".upper():
        return "it answers a NEEDS-JORGE question"
    if kind == "SMALL-ASK":
        if source.strip() == tempo_state.AUTO_ACCEPT_FROM:
            return None if any(x.get("by") == "autopilot" and x.get("decision") == n for x in accepts) else "no accepted head (A-n) names it"
        return None if source.strip() in tempo_state.SMALL_ASKS else f"SMALL-ASK from {source or 'nowhere'}: not a small ask"
    m = SOURCE.search(source)
    file = d / m[1] if m else next((p for p in sorted(d.glob("esc-*.md")) if tempo_asks._kind_in(read(p)) == kind), None)
    if not file or not file.is_file():
        return f"its source ({source or 'none'}) is not in the folder"
    if file.name == "task.md":
        costly = tempo_state.costly_source(d, question, "task.md", kind)
        return f"only an assumption may take it: {costly}" if costly else None
    if found := tempo_asks.critical(file, old=old):
        return f"only Jorge answers {file.name}: {tempo_asks.CRITICAL[found[0]]} ({found[1]})"
    if other := tempo_asks.not_recommended(file, choice, question):
        return f"it is not the recommendation of {file.name} ({other})"
    return None


def check_decisions(t):
    count, bad = 0, []
    for d in folders(t.d):
        st, file = state(d), d / "decisions.md"
        made = st.get("decisions") or []
        count += len(made)
        bad += [Wrong(f"D-{n}: {why}", file) for n, e in enumerate(made, 1) if (why := judge(d, n, e, st.get("audit_accepts") or [], older(st)))]
        if file.is_file():
            known = set(tempo_state.render_decisions(st).splitlines())
            bad += [Wrong(f"{x.split(' |')[0].lstrip('- ')} is not in the task state", file) for x in read(file).splitlines()
                    if re.match(r"- [DA]-\d+ \|", x) and x not in known and int(re.search(r"\d+", x)[0]) >
                    len(made if x.startswith("- D") else st.get("audit_accepts") or [])]
    if bad:
        raise Several(bad)
    return f"{count} decisions, each TEMPO's to take" if count else "no decision was taken"


def without_words(d, file, kind):
    """What is wrong with an answer "resumed without words", or None: only a CI-STUCK and a COSTLY stop take one, and
    each recommendation it took stands as an assumption the PR names."""
    if kind == "CI-STUCK":
        return None
    taken = [" ".join(re.sub(r"^\s*[-*]\s+", "", x).split()) for p in ("spec.md", "wo-01.md", "plan.md") if (d / p).is_file()
             for x in read(d / p).splitlines() if re.search(r"\(COSTLY \w+, taken without words\)", x)]
    if kind != "COSTLY" and not (kind in tempo_state.GATE_FILES and taken):
        return Wrong(f"{kind} was resumed without words: only a CI-STUCK or a COSTLY stop takes that", file)
    pr = d / "pr.md"
    named = " ".join(section(read(pr), 2).split()) if pr.is_file() else None
    if named is not None:
        left = [x for x in taken if x.split(" — ")[0] not in named]
        if left or not taken:
            return Form(f"§2 lacks the assumption {file.name} took: {left[0][:120] if left else 'none is tagged (COSTLY <class>, taken without words)'}", pr)
    return None


def recorded(file, kind, made):
    """Whether a decision records TEMPO's answer to an escalation: its `from` names the esc file, or for a gate of that
    kind the document the gate approves (`spec.md §1`, orchestrator 4.5.3); an old one names nothing."""
    gate = tempo_state.GATE_FILES.get(kind)
    for e in made:
        source, same = str(e.get("from") or ""), str(e.get("kind")).upper() == kind
        if re.search(rf"\b{re.escape(file.name)}", source) or same and (not source or gate and re.search(rf"\b{re.escape(gate)}", source)):
            return True
    return False


def check_escalations(t):
    count, bad = 0, []
    for d in folders(t.d):
        made = state(d).get("decisions") or []
        for file in sorted(d.glob("esc-*.md")):
            text = read(file)
            said, kind = section(text, 6), str(tempo_asks._kind_in(text) or "")
            count += 1
            if not re.search(r"^##\s+6\s", text, re.M):
                bad.append(Form("it has no §6 Answer", file))
            elif not tempo_state.answered(file):
                bad.append(Wrong("its §6 Answer is empty", file))
            elif re.search(r"\bresumed without words\b", said, re.I):
                bad += filter(None, [without_words(d, file, kind)])
            elif re.search(r"Autopilot: accepted|\bsession pick\b", said, re.I) and not recorded(file, kind, made):
                bad.append(Wrong("TEMPO answered it, and no decision records that", file))
    if bad:
        raise Several(bad)
    return f"{count} escalations answered" if count else "no escalation"


# ---------- checks 3 to 6 ----------

def qa_report(d, joint=False):
    """(the newest QA report, its text), judged by itself: its form, its result, a result for every criterion."""
    qa = newest(d, r"qa-joint-r(\d+)\.md" if joint else r"qa-r(\d+)\.md")
    if not qa:
        raise Wrong("no QA report", d)
    text = read(qa)
    findings, legacy = check_doc.check_file(str(qa), check_doc.load_templates())
    said = [x.split(": ", 1)[-1] for x in findings]
    wrong = [x for x in said if x.split(":")[0] not in FORM_RULES]
    if legacy or wrong:
        raise Wrong(wrong[0] if wrong else "an old layout", qa)
    if not re.match(r"[-*\s]*PASS\b", section(text, 6)):
        raise Wrong("Result is not PASS", qa)
    tags, none = criteria(d, joint)
    results = [check_doc.QA_LINE_RE.match(x) for x in section(text, 3).splitlines()]
    if left := sorted(tags - {m.group(1) for m in results if m}):
        raise Wrong(f"no result for {', '.join(left)}", qa)
    for m in filter(None, results):
        if m.group(2) != "PASS":
            raise Wrong(f"{m.group(1)} is {m.group(2)}", qa)
        if re.search(r"Method:\s+TEST\b", m.group(0)) and m.group(1) not in none:
            raise Wrong(f"{m.group(1)} is proven by a test, and its criterion does not read Live: NONE", qa)
    if said:
        raise Form(said[0], qa)
    return qa, text


def held(t, qa, text):
    """How the QA report `qa`, whose text is `text`, still holds for the head of `t`; Wrong when it does not."""
    tree = git(t.repo, "rev-parse", f"{t.head}^{{tree}}")
    heads = qa_heads(text)
    seen = next((h for h in heads if tempo_state.commit_of(t.repo, h)), None) if t.joint else (heads or [None])[0]
    if not seen:
        raise Form(f"§1 names no head{' of ' + str(t.repo) if t.joint else ''}", qa)
    if git(t.repo, "rev-parse", f"{seen}^{{tree}}") == tree:
        return f"{qa.name} PASS on the head's tree"
    if tempo_evidence.stamp_moved(str(t.repo), t.d / "stamp-moves.txt", seen, tree):
        return f"{qa.name} PASS, and only base updates that touched no criterion since"
    paths = moved_paths(t, seen)
    if not doc_only(t, paths):
        raise Wrong(f"code moved since QA saw {seen[:12]}: {', '.join(paths[:5])}", qa)
    return f"{qa.name} PASS, and only docs moved since"


def check_qa(t):
    tree = git(t.repo, "rev-parse", f"{t.head}^{{tree}}")
    if any(tree.startswith(h) for h in accepted(t, "3") if h):
        return "accepted by Jorge at the head's tree"
    return held(t, *qa_report(t.qa_dir, t.joint))


def qa_miss(d, repo, head):
    """Why check 3 of a task does not pass at `head`, or None. A check that cannot run is a reason too."""
    d = Path(d)
    t = argparse.Namespace(d=d, repo=repo, head=head, cfg=None, qa_dir=d, joint=False, accepts=())
    try:
        check_qa(t)
    except (Wrong, Several) as e:
        file = getattr(e, "file", None)
        return f"{Path(file).name}: {e}" if file and Path(file) != d else str(e)
    except (OSError, ValueError, SystemExit) as e:
        return f"could not run: {e}"
    return None


def check_repro(t):
    p = t.d / "repro.md"
    bug = "BUG" in str(state(t.d).get("flow", ""))
    settled = any(tempo_asks._kind_in(read(e)) == "NO-REPRO" and tempo_state.answered(e) for e in t.d.glob("esc-*.md"))
    if not p.exists():
        if bug and not settled:
            raise Wrong("a bug task with no repro.md", t.d)
        return "no reproduction test in this flow"
    body = section(read(p), 2)

    def field(name):
        m = re.search(rf"^\s*-\s*{name}:[ \t]*(.*)$", body, re.M)
        return m.group(1).strip() if m else ""

    if re.match(r"NIL\b", field("Test file")) and settled:
        return "not reproduced, and Jorge answered that"
    if not field("Test file"):
        raise Form("§2 names no Test file", p)
    where = ["--repo", str(t.repo), "--ref", t.head, "--file", field("Test file").strip("`"), "--name", field("Test name") or "NIL"]

    def guard(cmd, *more):
        r = subprocess.run([sys.executable, str(HERE / "tempo_repro.py"), cmd, *where, *more], capture_output=True, text=True, encoding="utf-8")
        return r.returncode, (r.stdout.strip() or r.stderr.strip() or "no output").splitlines()[0]

    code, line = guard("check", "--source-hash", field("Test source") or "NIL", "--blob", field("Test blob") or "NIL")
    if not code and line.startswith("PASS"):
        return line
    now = [guard("hash")[1].partition("SOURCE: ")[2].split(" ")[0], tempo_state.git(t.repo, "rev-parse", f"{t.head}:{where[5]}") or ""]
    if any(x.lower().startswith(h) for x in now for h in accepted(t, "4") if h and x):
        return "accepted by Jorge at the test's hash"
    raise Wrong(line, p)


def doc_items(d):
    """[(UPDATE or ADR, path, file)] the plan promised; raises when a line that is not NIL holds none."""
    spec = d / "spec.md"
    if spec.exists() and section(read(spec), 10):
        texts = [(spec, section(read(spec), 10))]
    else:
        texts = [(p, m.group(1)) for p in sorted(d.glob("wo-*.md"))
                 for m in re.finditer(r"^\s*-\s*DOCS:(.*?)(?=^\s*-\s*(?!ADR\b)[A-Z]{3,}:|^#|\Z)", read(p), re.M | re.S)]
    items = {}
    for file, text in texts:
        if re.match(r"[-\s]*NIL\b", text):
            continue
        found = re.findall(r"\b(Update|ADR)\b(?:\s*\([^)]*\))?:\s*`([^`]+)`", text)
        lines = [x for x in text.splitlines() if re.match(r"\s*-\s*(?:Update|ADR)\b", x)]
        if not found or len(found) < len(lines):
            raise Form("a docs line could not be read", file)
        for k, p in found:
            items.setdefault((k.upper(), p), file)
    return [(k, p, f) for (k, p), f in items.items()]


def slug(path):
    return re.sub(r"^(?:\d{4}-\d{2}-\d{2}|\d+)-", "", path.rsplit("/", 1)[-1])


def staged(t):
    """The docs a task staged or confirmed for a local docs home, by their path from it."""
    r = subprocess.run([sys.executable, str(DOCS), "staged", "--repo", str(t.repo), "--task-dir", str(t.d)], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise Wrong(f"tempo_docs.py staged: {(r.stderr.strip() or 'failed').splitlines()[-1]}")
    return re.findall(r"^(?:STAGED (.+) (?:NEW|CHANGED)|ACK (.+))$", r.stdout, re.M)


def check_docs(t):
    if t.docs_update is False:
        return "docs.update off"
    items = doc_items(t.d)
    if not items:
        return "no doc change was planned"
    changed = None if t.docs_local else set(git(t.repo, "-c", "core.quotePath=false", "diff", "--name-only", f"{t.base}..{t.head}").splitlines())
    held = [a or b for a, b in staged(t)] if t.docs_local else []
    pr = t.d / "pr.md"
    risks = section(read(pr), 5) if pr.is_file() else ""
    bad = []
    for kind, path, file in items:
        if path in risks:
            continue
        if kind == "UPDATE" and not (any(path == k or path.endswith("/" + k) for k in held) if t.docs_local else path in changed):
            bad.append(Wrong(f"{path} was planned and is not in the {'staged docs' if t.docs_local else 'diff'}", file))
        if kind == "ADR":
            folder = path.rsplit("/", 1)[0] + "/" if "/" in path else "."
            names = held if t.docs_local else git(t.repo, "-c", "core.quotePath=false", "ls-tree", "--name-only", t.head, folder).splitlines()
            if slug(path) not in {slug(n) for n in names}:
                bad.append(Wrong(f"{path} was planned and no ADR of that name is {'staged' if t.docs_local else 'at the head'}", file))
    if bad:
        raise Several(bad)
    return f"{len(items)} planned doc changes are in"


# The only words that may stand beside the letter or the yes: who answered, where, and option (a) in its own words. Any
# other word ("once F-2 is fixed", "after another review") may be a condition, so the answer is not plain.
PLAIN = set("yes ok answer answered option recommended jorge jorges by from via in the question dialog terminal chat slack "
            "open ship it pr now please go ahead with risk named as is utc gmt "
            "jan feb mar apr may jun jul aug sep oct nov dec january february march april june july august september october november december".split())


def pick(text):
    """The letter of the option that Jorge's own answer in an escalation takes, or None when it is not plain: a letter, or a
    yes to the one that §5 recommends, with nothing but PLAIN words, a date and a time beside it."""
    said = section(text, 6)
    if "?" in said or re.search(r"Autopilot: accepted|\bsession pick\b", said, re.I):
        return None
    said = re.sub(r"/tempo:resume\b(?:\s+[\w.-]*\d[\w.-]*)?|\besc-\d+(?:\.md)?\b|\b\d{4}-\d\d-\d\d\b|\b\d\d?:\d\d(?::\d\d)?\b", " ", re.sub(r"['\u2019]", "", said))
    words = [w for w in re.findall(r"\w+", said.lower()) if not w.isdigit()]
    letters = {w for w in words if w in ("a", "b", "c", "d")}
    if len(letters) > 1 or not set(words) <= PLAIN | letters:
        return None
    best = (tempo_asks._recommended(text) or [()])[0] if {"yes", "ok"} & set(words) else letters
    return next(iter(best)) if len(best) == 1 and letters <= set(best) else None


def high_open(t):
    """[(F-n, its findings file)] of the HIGH findings that no answer of Jorge's covers (orchestrator 3.10.6.1.1): those of
    the newest findings-r<N>.md of the task and of each slice, and of every QA or CI review round after it. Each stays open
    until a round that reviewed its fix (`Fixes:`) is without them: a later round of another kind reads only its own fix."""
    st = state(t.d)
    if older(st):
        return []
    places, look = folders(t.d), []
    for d in [x for x in places if x == t.d or re.fullmatch(re.escape(t.d.name) + r"-s\d+", x.name)]:
        rounds = [p for p in d.glob("findings-*.md") if tempo_state.ROUND_FILE.match(p.name)]
        at = {p: p.stat().st_mtime for p in rounds}
        fixes = {p: re.findall(r"^- Fixes: (\S+)\s*$", section(read(p), 1), re.M) for p in rounds}
        main = [p for p in rounds if re.fullmatch(r"findings-r\d+\.md", p.name)]
        last = max(main, key=lambda p: int(p.stem.split("-r")[1]), default=None)
        now = [p for p in rounds if p == last or p not in main and (last is None or at[p] >= at[last])]
        look += [p for p in now if not any(p.name in fixes[q] and q != p and at[q] >= at[p] for q in now)]
    left = [(f, p) for p in sorted(look) for f in re.findall(r"^###\s+(F-\d+):\s*HIGH\b", section(read(p), 2), re.M)]
    if not left:
        return []
    gates = {esc.name: (pick(read(esc)), esc.stat().st_mtime) for d in reversed(places) for esc in d.glob("esc-*.md")
             if tempo_asks._kind_in(read(esc)) == "GATE-PR"}
    if any(e.get("check") == "6" and e.get("by") != "autopilot" and tempo_state.same_code(t.repo, str(e.get("hash")).lower(), t.head)
           for _, src in tempo_state.accept_sources(t.d, st, t.accepts) for e in src.get("audit_accepts") or []):
        return []
    risks = [x for d in places for name, n in (("pr.md", 5), ("spec.md", 1)) if (d / name).is_file() for x in section(read(d / name), n).splitlines()
             if re.search(r"\bJorge['\u2019]s answer\b", x)]

    def his(line):  # the escalation a known-risk line cites is there, and he answered it, a GATE-PR with (a)
        return all(any(check_doc.answered_by_jorge(d / esc) and (tempo_asks._kind_in(read(d / esc)) != "GATE-PR" or pick(read(d / esc)) == "a") for d in places)
                   for esc in re.findall(r"\besc-\d+\.md", line))

    def covered(f, p):  # an answer after its round, or a line that names it; F numbers start again in every file and slice
        where = p.name if p.parent == t.d else f"{p.parent.name}/{p.name}"
        names = lambda x: re.findall(r"(?:[\w.-]+/)?findings-[\w-]+\.md", x) or [p.name]  # noqa: E731
        return any(letter == "a" and at >= p.stat().st_mtime for letter, at in gates.values()) or any(
            re.search(rf"\b{f}\b", x) and where in names(x) and his(x) for x in risks)
    return [(f, p) for f, p in left if not covered(f, p)]


def check_reviews(t):
    result, missing, unreviewed, notes, classes = tempo_state.review_audit(t.d, state(t.d), t.head, t.repo, t.order_check, t.accepts)
    t.notes += notes
    t.reviews = result, missing, unreviewed, classes
    t.high = [Wrong(f"{f} of {p.name if p.parent == t.d else p.parent.name + '/' + p.name} is HIGH and open, and no plain yes of Jorge's to option (a) of a GATE-PR covers it: raise GATE-PR (orchestrator 3.10.6.1.1)", p) for f, p in high_open(t)]
    if result != "FAIL" and not t.high:
        return "every owed lens ran" if result == "OK" else "accepted at this head"
    if result != "FAIL":
        raise Several(t.high)
    raise Several(t.high + [Wrong(f"MISSING {m}", t.d / "review") for m in missing] +
                            [Wrong(f"UNREVIEWED {classes.get(p, ('REWRITES', 'not classified'))[0]}: {classes.get(p, ('', 'not classified'))[1]}", t.repo / p)
                             for p in unreviewed])


def check_lane(t):
    if why := tempo_lane.broken(t.d, state(t.d), t.repo, t.head):
        raise Wrong(f"the fast lane does not fit: {'; '.join(why)}: move the task to lane M (orchestrator 3.1.1 step 7)", t.d)
    return "the change keeps the fast lane's limits"


def autopilot(t, failed):
    """'' when autopilot may accept this head's check 6 (orchestrator 4.5.2), else the first condition that fails."""
    if failed != {6}:
        return "a mismatch other than an unreviewed file" if failed - {6} else "check 6 did not run"
    if getattr(t, "high", True):
        return "a HIGH finding is open, or check 6 could not run"
    said = tempo_state.autopilot_verdict(*t.reviews)
    if said != "ACCEPTABLE":
        return said
    reports = sorted((p for p in t.d.glob("integration*.md") if re.fullmatch(r"integration(?:-docs-\d+)?\.md", p.name)), key=lambda p: p.stat().st_mtime)
    if not reports:
        return "no integration report"
    text = read(reports[-1])
    if not re.match(r"[-*\s]*PASS\b", section(text, 5)):
        return f"{reports[-1].name} §5 is not PASS"
    runs = [m[1] for x in section(text, 4).splitlines() if re.search(r"\bexit\b", x) and (m := re.search(r"\bTREE:?\s+`?([0-9a-f]{7,40})", x))]
    for sha in dict.fromkeys(runs):
        if not tempo_state.commit_of(t.repo, sha) or not doc_only(t, moved_paths(t, sha)):
            return f"{reports[-1].name} ran at {sha[:12]}, not at this head"
    if not runs and any(c[0] != "BOOKKEEPING" for c in t.reviews[3].values()):
        return f"{reports[-1].name} ran no test"
    return ""


CHECKS = ((3, check_qa), (4, check_repro), (5, check_docs), (6, check_reviews))


def child(spec, parent, a):
    """The audit's target for one `--child <folder>=<head>`: its base, repo and docs settings are its own."""
    folder, _, head = spec.rpartition("=")
    d = Path(folder).resolve()
    repo = d.parent.parent
    st = state(d)
    try:
        docs = json.loads(tempo_procs.cfg(repo, "docs", "--format", "json"))
    except Exception:
        docs = {}
    return argparse.Namespace(d=d, repo=repo, head=head, base=st.get("base_commit"), cfg=a.cfg, qa_dir=parent, joint=True, accepts=(parent,), notes=[],
                              docs_update=docs.get("update", True), docs_local=bool(docs.get("home_local")), order_check=tempo_state.order_check_on(repo))


def run(n, check, t, label=""):
    """[(n, Wrong)] of one check, its line printed."""
    try:
        said, found = check(t), []
    except Several as e:
        said, found = str(e), [(n, x) for x in e.found]
    except Wrong as e:
        said, found = str(e), [(n, e)]
    except (OSError, ValueError, SystemExit) as e:  # a check that cannot run is no pass
        said, found = f"could not run: {e}", [(n, Wrong(f"could not run: {e}"))]
    print(f"CHECK {n}: {'FAIL' if found else 'PASS'} | {label}{' '.join(said.split())}")
    for _, x in found:
        x.file = Path(x.file or t.d)
    return found


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--head")
    p.add_argument("--base")
    p.add_argument("--repo")
    p.add_argument("--cfg")
    p.add_argument("--order-check", action="store_true")
    p.add_argument("--docs-update", choices=["on", "off"], default="on")
    p.add_argument("--docs-local", action="store_true")
    p.add_argument("--child", action="append", default=[], metavar="FOLDER=HEAD")
    a = p.parse_args(argv)
    if bool(a.child) == bool(a.head and a.base):
        p.error("pass --head and --base, or a --child per repo of a workspace task")
    d = Path(a.dir).resolve()
    me = argparse.Namespace(d=d, repo=Path(a.repo).resolve() if a.repo else d.parent.parent, head=a.head, base=a.base, cfg=a.cfg, qa_dir=d, joint=False,
                            accepts=(), notes=[], docs_update=a.docs_update == "on", docs_local=a.docs_local, order_check=a.order_check)
    found = run(1, check_decisions, me) + run(2, check_escalations, me)
    targets, single = [me], not a.child
    if a.child:
        try:
            targets = [child(x, d, a) for x in a.child]
        except Wrong as e:
            targets, found = [], [*found, (3, Wrong(str(e), d))]
            print(f"CHECK 3: FAIL | {e}")
    for t in targets:
        for n, check in (*CHECKS, *([(7, check_lane)] if not a.child and (tempo_state.read(t.d) or {}).get("fast") else [])):
            found += run(n, check, t, f"{t.d.parent.parent.name}: " if a.child else "")
        for x in t.notes:
            print(f"NOTE: {x}")
    wrong = [(n, x) for n, x in found if not isinstance(x, Form)]
    for n, x in wrong:
        print(f"MISMATCH: {n} | {' '.join(str(x).split())} | {x.file}")
    for _, x in found:
        if isinstance(x, Form):
            print(f"FORM: {x.file} | {' '.join(str(x).split())}")
    if wrong:
        try:
            single = single and state(d).get("flow") != "WORKSPACE" and not state(d).get("parent")
        except Wrong:
            single = False
        if single:
            why = autopilot(me, {n for n, _ in found})
            print("AUTOPILOT: ACCEPT-6" if not why else f"AUTOPILOT: ASK | {why}")
        print("AUDIT: FAIL")
        return 3
    print("AUDIT: FORM" if found else "AUDIT: PASS")
    return 4 if found else 0


if __name__ == "__main__":
    sys.exit(main())
