#!/usr/bin/env python3
"""Check TEMPO artifacts against the document standard (structure only).

Usage: check_doc.py [--limit <name> ...] <file.md> [<file.md> ...]
Exit 0 = PASS, 1 = FAIL (findings printed as file:line: RULE: message), 2 = usage error.

The section list for each document type is read from the matching template in
../../artifact-templates/templates/, so editing a template changes what is checked.
Documents in the pre-0.6.0 ICAO layout are reported as LEGACY and pass.
A QA Report also gets rules METHOD, EVIDENCE, MISSING and RESULT: each criterion names a result
and a Method, a PASS cites its own qa/ file (qa/AC-n.* or qa/design/AC-n-*) that exists next to
the report, a + DESIGN line cites a qa/design/AC-n- file, Criteria results holds at least one
criterion line, and a PASS Result has no FAIL or BLOCKED criterion.
A QA Report also gets rule REPRO: a FAIL on a LIVE method (not + DESIGN) says how often it failed from fresh
state, `Reproduced: 2/2`, or `Reproduced: 1/2 INTERMITTENT` when the runs differed (qa 2.6).
A QA Report also gets rule DONEWHEN: every Done-when step `DW-n` of the Task Card next to it has a
`- DW-n:` line in Criteria results, a PASS step names the criteria that prove it (`By: AC-n`) and
each of them is PASS, no PASS or STAGE step hands the step to Jorge or the owner, and a PASS Result
has no FAIL or BLOCKED step. A `NOT BUILT` step (one Jorge chose not to build) needs its Task Card line marked
`NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)`, and such a line is walked NOT BUILT, nothing else.
Task Cards, Specs and PR Summaries get rule NOTBUILT (#199): a Task Card `DW-n` line set aside in words or per an
assumption, or `NOT BUILT` without `(Jorge, Q-n, D-n or esc-N.md)`, fails; a Spec's Done-when map gives `NOT BUILT` to exactly the
steps the Task Card marks so, and meets no step with criteria held per an assumption (`held ... per A-1`); a PR
Summary next to a Task Card names every NOT BUILT step in a `- Not built:` line of §1.
A Work Report, Integration Report or QA Report MAY end with an unnumbered `## Learned` section (before
`## Changes`), as its template shows; distill collects its lines.
A QA Report whose Criteria source is `criteria.md` (STANDALONE, /tempo:qa) also gets rule STANDALONE: no failure
in Failures returned to build names a Work Order (there is none; it goes to the PR author).
A QA Criteria document (/tempo:qa) gets rule CRITERIA: Criteria holds at least one `- [AC-n]` line, each with a
`Live:` part.
An Investigation gets rule ANSWERS: Questions holds 1 to 6 `- Q-n:` lines, each answered once in Answers as
`- Q-n: FACT|INFERENCE|NOT FOUND. <answer>. Evidence: <...>`, a FACT citing a path:line or a `command`, and no
answer for a question Questions lacks.
A Findings document also gets rule BLOCKING: every confirmed MEDIUM has a Failure scenario and a
`Blocking: yes|no` line, and a `Blocking: yes` MEDIUM names what it breaks and why it can't wait.
A Raw Findings document of a diff lens (CORRECTNESS, SECURITY, SPEC) is held to BLOCKING too, HIGH candidates included, and to
rule CANDIDATE: each candidate names its Introduced, Area, Fix kind, Failure scenario, Blocking and Evidence, which
tempo_findings.py copies into the findings file.
An unanswered Escalation gets rule CRITICAL: §2 holds one plain `Critical: <code>` line, which decides whose answer it needs. So
does each open decision `D-n` of a Spec or Plan, in its own line.
A Raw Findings document gets rules READING and SETASIDE: a `- Reading:` line sets the reviewer's interpretation of the
request beside the behaviour the diff ships, and is there for the SPEC lens and for CORRECTNESS at QUICK or SLICE depth; each `## 4 Set aside`
line is in the three-part form. A raw findings file written before §4 existed passes without it (ADDED_LATER).
Task Card §5, Spec §1 and PR Summary §2 get rule ASSUMPTION: an assumption that starts the three-part form
(`<chosen> — instead of <other> — if wrong: <what changes>`) finishes it; the older one-part form passes.
Specs, Work Orders, Plans and Task Cards get rule COSTLY: a `COSTLY:` marker sits on a D-n or Q-n question with a
recommendation, names DATA, ACCESS or CONTRACT, and a document holds at most 3.
A Work Order gets rule RUNNABLE: every line of §5 Verification is one command in backticks that runs as it is written (or a
LIVE, CI or NIL line): no prose, no second command, no placeholder, and nothing that runs a whole test folder, package or
suite (tempo_affected.py decides).
With --limit <name> (one per qa.limitations entry), a Spec, Work Order, Plan or QA Criteria document also gets a
`WARN LIMIT:` line per criterion whose Live line has a real surface and that names the limitation (triage-rubric
3.11.6). A warning never changes the RESULT line or the exit code.
"""
import os
import re
import sys

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "orchestrator", "scripts"))
import tempo_affected  # noqa: E402

TEMPLATE_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "artifact-templates", "templates"))

TITLE_RE = re.compile(r"^#\s+([^:#]+?)\s*:")
SECTION_RE = re.compile(r"^##\s+(\d{1,2})\s+(.+?)\s*$")
CHANGES_RE = re.compile(r"^##\s+Changes\s*$", re.IGNORECASE)
LEARNED_RE = re.compile(r"^##\s+Learned\s*$", re.IGNORECASE)
LEGACY_RE = re.compile(r"^[A-Z][A-Z ]+[A-Z]\s{2,}.*\bAMDT\s+\d+")
PLACEHOLDER_RE = re.compile(r"\{\{[^}]*\}\}")
AC_DEF_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+\[(AC-\d+)\]")
QA_AC_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+[*\[]*AC-\d+")  # any criterion-like line; QA_LINE_RE then rejects drift
QA_LINE_RE = re.compile(r"^\s*-\s+(AC-\d+):\s+(PASS|FAIL|BLOCKED)\.\s+Method:\s+"
                        r"(?:LIVE-API|LIVE-WEB|LIVE-MOBILE|LIVE-CLI|TEST \((?:cosmetic|additive|refactor|config|guard|docs|bar|race|external|fault)\))(?:\s*\+\s*(?:DESIGN-FLOW|DESIGN))?\.")
QA_DW_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+[*\[]*DW-\d+")
QA_DW_LINE_RE = re.compile(r"^\s*-\s+(DW-\d+):\s+(PASS|FAIL|BLOCKED|STAGE|NOT BUILT)\b(.*)$")
TASK_DW_RE = re.compile(r"^\s*-\s+(DW-\d+):")
# A Done-when step Jorge chose not to build (rubric 2.10.3): its Task Card line ends `NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)`.
FENCE_RE = re.compile(r"```[^`]*$")  # opens or closes a fence; ```cmd``` on one line does neither
NOT_BUILT_RE = re.compile(r"\bNOT BUILT\b")
NOT_BUILT_OK_RE = re.compile(r"\bNOT BUILT:\s*\S.*\(Jorge,\s*((?:Q|D)-\d+|esc-\d+\.md)\)")
# A step set aside some other way (#199), in the two forms triage writes when it does: "is not built as written" and a
# trailing "; see assumption A-1 (...)." marker that gives an assumption as the reason. Narrow on purpose: a ticket's
# own words ("Index not built yet", "the delimiter (per A-1).", "skipped per A-2's calendar") are not set-asides, and a
# set-aside worded otherwise is still caught where it counts, by the Spec's held-per rule and QA's DONEWHEN walk.
SET_ASIDE_DW_RE = re.compile(
    r"\bnot built as (?:written|stated|asked)\b"
    r"|[;,]\s*see (?:assumption )?A-\d+\b(?:\s*\([^)]*\))?[.\s]*$", re.IGNORECASE)
HELD_BY_ASSUMPTION_RE = re.compile(r"\b(?:held|met|kept|done|satisfied|covered)\b[^.;]*\b(?:per|by) (?:assumption )?A-\d+\b",
                                   re.IGNORECASE)
DW_MAP_ENTRY_RE = re.compile(r"(DW-\d+)\s*(?:\u2192|->)\s*(.*?)(?=\s*\bDW-\d+\s*(?:\u2192|->)|$)")
HANDED_OFF_RE = re.compile(r"\b(?:left to|leaves? (?:it|this|the \w+) to|for (?:Jorge|the owner|the user) to"
                           r"|(?:Jorge|the owner|the user) (?:will|can|should|must) (?:post|do|close|send|run))\b",
                           re.IGNORECASE)
QA_EVIDENCE_RE = re.compile(r"Evidence:\s*(.*?)(?:\s+Supporting:|$)")
QA_PATH_RE = re.compile(r"qa/[^\s,;`'\")]+")
QA_REPRO_RE = re.compile(r"\bReproduced:\s*(\d+)\s*/\s*(\d+)(\s+INTERMITTENT\b)?")
FINDING_RE = re.compile(r"^###\s+([FC]-\d+):\s*(HIGH|MEDIUM|LOW)\b", re.IGNORECASE)
FINDING_HEAD_RE = re.compile(r"^###\s+([FC]-\d+)\b")
SCENARIO_RE = re.compile(r"^\s*[-*]\s+Failure scenario:[ \t]*(.*)$", re.IGNORECASE)
BLOCKING_RE = re.compile(r"^\s*[-*]\s+Blocking:\s*(yes|no)\b(.*)$", re.IGNORECASE)
NIL_RE = re.compile(r"^(?:nil|none|n/a)?\.?$", re.IGNORECASE)
# Sections a template gained after documents of its type were already written: a document without one still passes.
ADDED_LATER = {"raw findings": {(4, "set aside")}}
READING_RE = re.compile(r"^\s*[-*]\s+Reading:\s*(.*)$")
THREE_PART_START = re.compile(r"[\u2014\u2013]\s*instead of\b|\s--?\s+instead of\b", re.IGNORECASE)
THREE_PART_RE = re.compile(r"\binstead of\b.+\bif wrong:\s*\S", re.IGNORECASE)
COSTLY_RE = re.compile(r"\bCOSTLY:")
COSTLY_OK_RE = re.compile(r"^\s*-\s+(?:D|Q)-\d+:.*\bRecommended:\s*(?!NIL\b)\S.*\bCOSTLY:\s*(?:DATA|ACCESS|CONTRACT)\b")
DECISIONS = {"spec": 1, "plan": 7}  # the section of the open decisions
DECISION_RE = re.compile(r"^(\s*)[-*]\s+\[?\**(D-\d+)\b")
COSTLY_TYPES = {"spec", "work order", "plan", "task card"}
ASSUMPTION_SECTIONS = {"task card": "assumptions", "spec": "assumptions and open decisions", "pr summary": "assumptions"}


def norm(title):
    return re.sub(r"\s+", " ", title).strip().lower()


def load_templates():
    types = {}
    if not os.path.isdir(TEMPLATE_DIR):
        return types
    for name in sorted(os.listdir(TEMPLATE_DIR)):
        if not name.endswith(".md"):
            continue
        with open(os.path.join(TEMPLATE_DIR, name), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        m = TITLE_RE.match(lines[0]) if lines else None
        if not m:
            continue
        sections = [(int(s.group(1)), s.group(2)) for s in map(SECTION_RE.match, lines) if s]
        types[norm(m.group(1))] = {"template": name, "sections": sections,
                                   "learned": any(LEARNED_RE.match(x) for x in lines)}
    return types


def check_file(path, templates):
    findings = []

    def add(lineno, rule, msg):
        findings.append(f"{path}:{lineno}: {rule}: {msg}")

    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return [f"{path}:0: IO: {exc}"], False
    if not lines:
        add(1, "SHAPE", "document is empty")
        return findings, False
    if LEGACY_RE.match(lines[0]):
        return [], True

    m = TITLE_RE.match(lines[0])
    spec = templates.get(norm(m.group(1))) if m else None
    if spec is None:
        known = ", ".join(sorted(t.title() for t in templates)) or "none (templates missing)"
        add(1, "TITLE", f"line 1 must be '# <Type>: <task-id>' with a known type. Known: {known}")
        return findings, False

    # Collect ## sections, skipping fenced code.
    found, in_fence, current = [], False, None
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
        if in_fence:
            if current:
                current["body"].append(line)
            continue
        s = SECTION_RE.match(line)
        if s or CHANGES_RE.match(line) or line.startswith("## "):
            current = {"num": int(s.group(1)) if s else None, "title": s.group(2) if s else line[3:].strip(),
                       "line": i, "body": [], "changes": bool(CHANGES_RE.match(line)),
                       "learned": bool(spec.get("learned") and LEARNED_RE.match(line))}
            found.append(current)
        elif current:
            current["body"].append(line)
        if PLACEHOLDER_RE.search(line):
            add(i, "PLACEHOLDER", f"leftover template placeholder {PLACEHOLDER_RE.search(line).group(0)}")

    expected = spec["sections"]
    later = ADDED_LATER.get(norm(m.group(1)), set())
    numbered = [f for f in found if not f["changes"] and not f["learned"]]
    for f in numbered:
        if f["num"] is None or (f["num"], norm(f["title"])) not in {(n, norm(t)) for n, t in expected}:
            add(f["line"], "SECTION", f"'{f['title']}' is not a section of {spec['template']}. Allowed extra: '## Changes'"
                + (", '## Learned'" if spec.get("learned") else ""))
    got = [(f["num"], norm(f["title"])) for f in numbered]
    for n, t in expected:
        if (n, norm(t)) not in got and (n, norm(t)) not in later:
            add(1, "SECTION", f"missing section '## {n} {t}' (template {spec['template']})")
    order = [g for g in got if g in {(n, norm(t)) for n, t in expected}]
    if order != sorted(order, key=lambda g: g[0]):
        add(1, "ORDER", "sections are not in template order")
    changes = [f for f in found if f["changes"]]
    if changes and found[-1] is not changes[-1]:
        add(changes[-1]["line"], "SECTION", "'## Changes' must be the last section")
    learned = [f for f in found if f["learned"]]
    if len(learned) > 1:
        add(learned[1]["line"], "SECTION", "'## Learned' appears more than once")
    elif learned and any(f["line"] > learned[0]["line"] for f in numbered):
        add(learned[0]["line"], "SECTION", "'## Learned' goes after the numbered sections")

    for f in found:
        if not any(b.strip() for b in f["body"]):
            add(f["line"], "EMPTY", f"section '{f['title']}' is empty. Write NIL")

    seen = {}
    for i, line in enumerate(lines, start=1):
        a = AC_DEF_RE.match(line)
        if a:
            if a.group(1) in seen:
                add(i, "TAG", f"{a.group(1)} is defined twice (first at line {seen[a.group(1)]})")
            seen.setdefault(a.group(1), i)

    if norm(m.group(1)) == "qa report":
        check_qa(lines, os.path.dirname(os.path.abspath(path)), add)
    if norm(m.group(1)) == "findings":
        check_findings(lines, add)
    kind = norm(m.group(1))
    if kind == "raw findings":
        check_raw(found, add)
        if re.search(r"^- Lens:\s*(?:CORRECTNESS|SECURITY|SPEC)\s*$", "\n".join(lines), re.M):
            check_findings(lines, add, raw=True)
    if kind in ASSUMPTION_SECTIONS:
        check_assumptions(found, ASSUMPTION_SECTIONS[kind], kind == "spec", add)
    if kind in COSTLY_TYPES:
        check_costly(lines, add)
    if kind == "escalation":
        check_critical(found, add)
    if kind in DECISIONS:
        check_decisions(found, DECISIONS[kind], add)
    if kind == "work order":
        for i, what, text in tempo_affected.order_lines("\n".join(lines)):
            if what == "BAD":
                add(i, "RUNNABLE", "a §5 line holds one runnable command in backticks, or starts with LIVE, CI or NIL")
            elif what in ("RUN", "SLOW") and (why := tempo_affected.not_runnable(text)):
                add(i, "RUNNABLE", f"`{text[:80]}`: {why}")
    if kind in ("task card", "spec", "pr summary"):
        check_not_built(kind, lines, found, os.path.dirname(os.path.abspath(path)), add)
    if norm(m.group(1)) == "qa criteria":
        check_criteria(lines, add)
    if norm(m.group(1)) == "investigation":
        check_investigation(lines, add)
    return findings, False


def task_steps(folder):
    """{DW-n: its whole Task Card line} from the task.md next to a document, or None when there is none."""
    task = os.path.join(folder, "task.md")
    if not os.path.isfile(task):
        return None
    with open(task, encoding="utf-8") as fh:
        return {m.group(1): x for x, m in ((x, TASK_DW_RE.match(x)) for x in fh.read().splitlines()) if m}


def _text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def answered_by_jorge(path):
    """Whether an escalation file is there and its §6 holds an answer of Jorge's own, not TEMPO's or a session's."""
    try:
        said = re.search(r"^##\s+6\b[^\n]*\n(.*?)(?=^##\s|\Z)", _text(path), re.M | re.S)
    except OSError:
        return False
    said = said[1].strip() if said else ""
    return bool(said) and not re.fullmatch(r"[-*\s]*(?:NIL\.?|\{\{.*\}\})", said, re.S | re.I) and not re.search(r"Autopilot: accepted|\bsession pick\b", said, re.I)


def set_aside(line, folder):
    """Jorge's answer that sets a Done-when step aside (Q-n, D-n, or an esc-N.md he answered), or None."""
    m = NOT_BUILT_OK_RE.search(line)
    return m[1] if m and (not m[1].startswith("esc-") or answered_by_jorge(os.path.join(str(folder or ""), m[1]))) else None


def check_not_built(kind, lines, found, folder, add):
    """Rule NOTBUILT (#199): only Jorge sets aside a Done-when step the ticket states (rubric 2.10.3). The Task Card marks
    it `NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)`, never by an assumption; the Spec maps it `DW-n -> NOT BUILT` and no other step so,
    and never meets a step with criteria held per an assumption; the PR Summary names each one in a `- Not built:` line."""
    if kind == "task card":
        for i, line in enumerate(lines, start=1):
            d = TASK_DW_RE.match(line)
            if not d:
                continue
            if NOT_BUILT_RE.search(line):
                if not set_aside(line, folder):
                    add(i, "NOTBUILT", f"{d.group(1)} is NOT BUILT only on Jorge's answer: end the line "
                        "'NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)' (rubric 2.10.3)")
            elif SET_ASIDE_DW_RE.search(line):
                add(i, "NOTBUILT", f"{d.group(1)} is set aside without Jorge: an assumption or a rule never drops a "
                    "Done-when step. Ask the rubric 2.10.3 question, ending 'NEEDS-JORGE DONE-WHEN DW-n'")
        return
    steps = task_steps(folder)
    marked = {t for t, x in (steps or {}).items() if set_aside(x, folder)}
    if kind == "spec":
        for i, line in enumerate(lines, start=1):
            mp = re.match(r"^\s*-\s+Done-when map:\s*(.*)$", line)
            if not mp:
                continue
            entries = {t: e.strip() for t, e in DW_MAP_ENTRY_RE.findall(mp.group(1))}
            for tag, entry in entries.items():
                if entry.startswith("NOT BUILT"):
                    if steps is not None and tag not in marked:
                        add(i, "NOTBUILT", f"{tag} maps to NOT BUILT but its Task Card line is not marked "
                            "'NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)': only Jorge's answer sets a step aside (architect SPEC 5.4)")
                elif tag in marked:
                    add(i, "NOTBUILT", f"{tag} is NOT BUILT in the Task Card: map it 'DW-n \u2192 NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)'")
                elif HELD_BY_ASSUMPTION_RE.search(entry):
                    add(i, "NOTBUILT", f"{tag} is met 'per' an assumption: an assumption never meets a Done-when step. "
                        "Map criteria that do it, or a D-n DONE-WHEN for Jorge (architect SPEC 5.4)")
            for tag in sorted(marked - set(entries)):
                add(i, "NOTBUILT", f"the Done-when map has no entry for {tag}, which the Task Card marks NOT BUILT")
        return
    if kind == "pr summary" and marked:
        summary = next((f for f in found if f["num"] == 1), None)
        said = " ".join(x for _, x in body_lines(summary) if re.match(r"^\s*-\s+Not built:", x)) if summary else ""
        for tag in sorted(marked):
            if not re.search(rf"\b{tag}\b", said):
                add(summary["line"] if summary else 1, "NOTBUILT", f"the Task Card marks {tag} NOT BUILT: name it in a "
                    "'- Not built:' line of §1, and at the top of the PR body (orchestrator 3.12)")


def body_lines(sec):
    """(line number, text) of a collected section's body."""
    return [(sec["line"] + k, x) for k, x in enumerate(sec["body"], start=1)]


def loose(body):
    """[(index, line)] of a §2 Candidate findings that would be lost: text before the first `### C-n` heading that is not
    NIL, and a candidate written as a bullet or another heading. Fenced quotes after a heading are left out."""
    out, fence, started = [], False, False
    for i, line in enumerate(body):
        if FENCE_RE.match(line.lstrip()):
            fence = not fence
        elif fence and started or not line.strip():
            continue
        elif re.match(r"###\s+C-\d+\b", line):
            started = True
            continue
        elif not re.match(r"\s*(?:[-*+]|\d+\.|#+)?\s*[*`\[]*C-\d+\b[*`\]]*\s*[:\u00b7(]", line) and (started or NIL_RE.match(re.sub(r"^\s*[-*]\s+", "", line).strip())):
            continue
        if not started or not FENCE_RE.match(line.lstrip()):
            out.append((i, line.strip()))
    return out


def check_raw(found, add):
    """Raw Findings: the candidates' headings, the READING line (review-rules §3.6) and the Set aside lines (§4)."""
    second = next((f for f in found if f["num"] == 2), None)
    for i, line in loose(second["body"]) if second else []:
        add(second["line"] + 1 + i, "CANDIDATE", f"`{line[:80]}`: §2 holds only candidates under a heading '### C-n: HIGH|MEDIUM|LOW · `path:line`', or NIL")
    scope = next((f for f in found if f["num"] == 1), None)
    aside = next((f for f in found if f["num"] == 4 and norm(f["title"]) == "set aside"), None)
    text = "\n".join(scope["body"]) if scope else ""
    lens = re.search(r"Lens:\s*([A-Z-]+)", text)
    depth = re.search(r"Depth:\s*([A-Z]+)", text)
    narrow = re.search(r"Kind:\s*NARROW", text)  # review-rules 2.4: the FULL round read the request
    owed = bool(lens) and not narrow and (lens.group(1) == "SPEC" or (lens.group(1) == "CORRECTNESS" and depth and depth.group(1) in ("QUICK", "SLICE")))
    reading = [(i, READING_RE.match(x)) for i, x in body_lines(scope)] if scope else []
    reading = [(i, r) for i, r in reading if r]
    for i, r in reading:
        v = r.group(1).strip()
        if not NIL_RE.match(v) and not (re.search(r"Wanted:\s*\S", v) and re.search(r"Delivered:\s*\S", v)):
            add(i, "READING", "the Reading line reads '- Reading: Wanted: <your interpretation of the request>. "
                "Delivered: <the behaviour this diff ships>.'")
        elif NIL_RE.match(v) and owed and aside:
            add(i, "READING", f"the {lens.group(1)} lens at this depth reads the request against the diff: fill the Reading line")
    if owed and aside and not reading:  # a file written before §4 and the Reading line existed is not held to them
        add(scope["line"], "READING", f"the {lens.group(1)} lens at this depth needs a '- Reading: Wanted: ... Delivered: ...' line in §1")
    for i, x in body_lines(aside) if aside else []:
        t = x.strip()
        if not t.startswith(("- ", "* ")) or NIL_RE.match(t[2:].strip()):
            continue
        if not THREE_PART_RE.search(t):
            add(i, "SETASIDE", "a Set aside line reads '- <AC-n or the request's words>: read as <the reading taken> "
                "— instead of <the stricter reading> — if wrong: <what changes>'")


def check_assumptions(found, title, spec_only_tagged, add):
    """An assumption in the three-part form has all three parts. The one-part form of older documents passes."""
    sec = next((f for f in found if f["num"] is not None and norm(f["title"]) == title), None)
    for i, x in body_lines(sec) if sec else []:
        t = x.strip()
        if not t.startswith(("- ", "* ")) or (spec_only_tagged and not re.match(r"[-*]\s+Assumption:", t)):
            continue
        if THREE_PART_START.search(t) and not THREE_PART_RE.search(t):
            add(i, "ASSUMPTION", "an assumption in the three-part form reads '<the reading chosen> — instead of "
                "<the other reading> — if wrong: <what changes>'")


def check_costly(lines, add):
    """COSTLY marks a question that is costly to reverse (orchestrator 4.5.1): kept rare and well formed."""
    hits, in_fence = [], False
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
        if in_fence or not COSTLY_RE.search(line):
            continue
        hits.append(i)
        if not COSTLY_OK_RE.match(line):
            add(i, "COSTLY", "a COSTLY marker goes on a D-n or Q-n question with a recommendation, as "
                "'... Recommended: <x>, because <reason>. COSTLY: DATA|ACCESS|CONTRACT: <why all three conditions hold>'")
    if len(hits) > 3:
        add(hits[3], "COSTLY", f"{len(hits)} COSTLY questions: at most 3, each passing the three conditions on its own")


def critical_codes():
    with open(os.path.join(TEMPLATE_DIR, "escalation.md"), encoding="utf-8") as fh:
        return re.findall(r"[A-Z-]{2,}", re.search(r"^Critical: \{\{([^:]*):", fh.read(), re.M).group(1))


def check_decisions(found, section, add):
    """Each open decision of a Spec or Plan says whether its recommendation touches the critical list: on autopilot nobody
    else looks (orchestrator 4.5.1)."""
    codes, open_ = critical_codes(), []
    for i, line in [x for f in found if f["num"] == section for x in body_lines(f)]:
        m = DECISION_RE.match(line)
        if m:
            open_.append([i, m.group(2), len(m.group(1)), line])
        elif open_ and open_[-1][3] is not None:
            if not line.strip() or re.match(r"\s*[-*]\s", line) and len(line) - len(line.lstrip()) <= open_[-1][2]:
                open_.append([0, None, 0, None])  # the decision ended
            else:
                open_[-1][3] += "\n" + line
    for i, tag, _, text in open_:
        said = re.findall(r"\bCritical:\W*([A-Z-]+)\b(?!\s*\|)", text or "")
        if tag and (len(said) != 1 or said[0] not in codes):
            add(i, "CRITICAL", f"{tag} needs one 'Critical: <code>' after its recommendation, the code one of {', '.join(codes)}")


def check_critical(found, add):
    """An open escalation says whether its recommendation touches the critical list; an answered one (it may be from an
    older TEMPO) is not held to it. The codes are the template's."""
    part = {f["num"]: f for f in found}
    answer = "\n".join(part[6]["body"]).strip() if 6 in part else ""
    if 2 not in part or answer and not NIL_RE.match(answer):
        return
    codes = critical_codes()
    said = [m.group(1) for x in part[2]["body"] for m in [re.match(r"Critical:\s*([A-Z-]+)(?!\s*\|)\b", x)] if m]
    if len(said) != 1 or said[0] not in codes:
        add(part[2]["line"], "CRITICAL", f"§2 needs one plain line 'Critical: <code>', the code one of {', '.join(codes)}")


def blank(text):
    """NIL or too short to be a scenario (the board treats under 10 characters as missing)."""
    text = text.strip()
    return len(text) < 10 or bool(NIL_RE.match(text))


CANDIDATE_FIELDS = {"Introduced": r"INTRODUCED BY \S+ F-\d+|REPEAT\b|NIL\b", "Area": r"\S", "Fix kind": r"(?:LOCAL|STATE)\b", "Evidence": r"\S"}


def check_findings(lines, add, raw=False):
    """Findings: a confirmed MEDIUM says whether it blocks and how it fails, so the board's bar can read it. `raw`: a
    reviewer's candidates, which hold every field the findings file needs; a HIGH one too, since its check may make it MEDIUM."""
    section, in_fence, blocks = None, False, []
    wanted = "candidate findings" if raw else "confirmed findings"
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line.lstrip()):
            in_fence = not in_fence
            continue
        if in_fence:  # an Evidence line may be empty when its quote stands in a fence right under it (review-rules 4.7.7)
            if blocks and section == wanted and line.strip() and re.match(r"\s*[-*]\s+Evidence:\s*$", next((x for x in reversed(blocks[-1]["body"]) if x.strip()), "")):
                blocks[-1]["body"].append("- Evidence: in the fence")
            continue
        if line.startswith("## "):
            s = SECTION_RE.match(line)
            section = norm(s.group(2)) if s else None
            continue
        if section != wanted:
            continue
        f = FINDING_RE.match(line)
        if not f and FINDING_HEAD_RE.match(line):
            add(i, "SEVERITY", f"{FINDING_HEAD_RE.match(line).group(1)} needs a severity of HIGH, MEDIUM or LOW, "
                "in English whatever the project language (document-standard §1.5)")
        if f:
            blocks.append({"id": f.group(1), "severity": f.group(2).upper(), "line": i, "scenario": None, "blocking": None, "body": []})
        elif blocks:
            blocks[-1]["body"].append(line)
            sc, bl = SCENARIO_RE.match(line), BLOCKING_RE.match(line)
            if sc and blocks[-1]["scenario"] is None:
                blocks[-1]["scenario"] = sc.group(1)
            if bl and blocks[-1]["blocking"] is None:
                blocks[-1]["blocking"] = (bl.group(1).lower(), bl.group(2), i)
    for k, b in enumerate(blocks):
        tag = b["id"]
        if raw and any(x["id"] == tag for x in blocks[:k]):
            add(b["line"], "CANDIDATE", f"two candidates are numbered {tag}: give each its own number")
        for name, form in CANDIDATE_FIELDS.items() if raw else ():
            if not any(re.match(rf"\s*[-*]\s+{name}:\s*(?:{form})", x) for x in b["body"]):
                add(b["line"], "CANDIDATE", f"{tag} needs a '- {name}:' line as review-rules §4.7 says")
        if b["severity"] == "LOW" or b["severity"] == "HIGH" and not raw:
            continue
        if b["scenario"] is None or blank(b["scenario"]):
            add(b["line"], "BLOCKING", f"{tag} is {b['severity']} but has no '- Failure scenario:' with a concrete input and wrong result")
        if b["blocking"] is None:
            add(b["line"], "BLOCKING", f"{tag} is {b['severity']} but has no '- Blocking: yes|no' line")
            continue
        answer, rest, at = b["blocking"]
        if answer != "yes":
            continue
        breaks = re.search(r"Breaks:\s*(.*?)(?:\.\s+Can't wait:|$)", rest)
        wait = re.search(r"Can't wait:\s*(.*)$", rest)
        if not breaks or NIL_RE.match(breaks.group(1).strip()):
            add(at, "BLOCKING", f"{tag} says Blocking: yes but 'Breaks:' names no criterion, Done-when line, Spec §10 item (DOCS (b)) or CODE")
        if not wait or NIL_RE.match(wait.group(1).strip()):
            add(at, "BLOCKING", f"{tag} says Blocking: yes but 'Can't wait:' gives no reason it cannot be a follow-up")


def sections(lines):
    """[(lineno, section title in lower case or None, line)] outside fenced code, for the lines under a ## heading."""
    out, section, in_fence = [], None, False
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
        if in_fence:
            continue
        if line.startswith("## "):
            s = SECTION_RE.match(line)
            section = norm(s.group(2)) if s else None
            continue
        out.append((i, section, line))
    return out


def check_criteria(lines, add):
    """QA Criteria: the list Jorge approves before a standalone QA; each criterion says how deep QA checks it."""
    head, crit = None, 0
    for i, line in enumerate(lines, start=1):
        if SECTION_RE.match(line) and norm(SECTION_RE.match(line).group(2)) == "criteria":
            head = i
    for i, section, line in sections(lines):
        if section != "criteria":
            continue
        a = AC_DEF_RE.match(line)
        if not a:
            continue
        crit += 1
        if not re.search(r"\bLive:\s*\S", line):
            add(i, "CRITERIA", f"{a.group(1)} has no 'Live:' part (triage-rubric 3.11: a surface and steps, or NONE (<class>: ...))")
    if head and not crit:
        add(head, "CRITERIA", "Criteria holds no '- [AC-n] ...' line")


LIMIT_TYPES = {"spec", "work order", "plan", "qa criteria"}


def limit_warnings(path, limits):
    """A line per LIVE criterion that names something QA on this machine cannot reach. A hint, not a verdict: the
    criterion may mention the service and still be shown without it."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    m = TITLE_RE.match(lines[0]) if lines else None
    if not m or norm(m.group(1)) not in LIMIT_TYPES:
        return []
    blocks = []
    for i, _, line in sections(lines):
        a = AC_DEF_RE.match(line)
        if a:
            blocks.append((i, a.group(1), [line]))
        elif blocks and line.startswith((" ", "\t")):
            blocks[-1][2].append(line)
        elif blocks and line.strip():
            blocks.append((i, None, []))  # the criterion ended
    out = []
    for i, tag, body in blocks:
        text = "\n".join(body)
        if tag and re.search(r"\bLive:\s*(?!NONE\b)\S", text):
            for name in limits:
                words = [re.escape(w) for w in re.split(r"[\s_-]+", name) if w]
                if words and re.search(r"(?<!\w)" + r"[\s_-]+".join(words) + r"(?!\w)", text, re.IGNORECASE):
                    out.append(f"{path}:{i}: WARN LIMIT: {tag} is LIVE and names '{name}', which QA on this machine "
                               "cannot reach (triage-rubric 3.11.6: Live: NONE (external: ...) with a test)")
    return out


QUESTION_RE = re.compile(r"^\s*-\s+(Q-\d+):\s*\S")
ANSWER_RE = re.compile(r"^\s*-\s+(Q-\d+):\s+(FACT|INFERENCE|NOT FOUND)\.\s+(.*)$")
# path:line as tempo_inv.py CITED reads it: repo-relative or absolute, with or without an extension (Makefile:3);
# the file name needs a non-digit, so a time (10:30) is not a citation
FACT_CITE_RE = re.compile(r"(?<![\w/.:@+-])/?(?:[\w.@+-]+/)*[\w.@+-]*[A-Za-z_][\w.@+-]*:\d+|`[^`]+`")


def check_investigation(lines, add):
    """Investigation: closed numbered questions, each answered once, a FACT with something a reader can re-check."""
    asked, answered, head = {}, {}, {}
    for i, line in enumerate(lines, start=1):
        s = SECTION_RE.match(line)
        if s:
            head[norm(s.group(2))] = i
    for i, section, line in sections(lines):
        if section == "questions":
            q = QUESTION_RE.match(line)
            if q:
                if q.group(1) in asked:
                    add(i, "ANSWERS", f"{q.group(1)} is asked twice")
                asked.setdefault(q.group(1), i)
        elif section == "answers" and re.match(r"^\s*-\s+Q-\d+", line):
            a = ANSWER_RE.match(line)
            if not a:
                add(i, "ANSWERS", "answer line must read '- Q-n: FACT|INFERENCE|NOT FOUND. <answer>. Evidence: <...>'")
                continue
            tag, kind, rest = a.groups()
            if tag in answered:
                add(i, "ANSWERS", f"{tag} is answered twice")
            answered.setdefault(tag, i)
            ev = re.search(r"Evidence:\s*(.*)$", rest)
            if not ev or NIL_RE.match(ev.group(1).strip()):
                add(i, "ANSWERS", f"{tag} has no Evidence: (FACT: path:line or a `command`; NOT FOUND: what was searched)")
            elif kind == "FACT" and not FACT_CITE_RE.search(ev.group(1)):
                add(i, "ANSWERS", f"{tag} is FACT but its Evidence cites no path:line and no `command`")
    if "questions" in head and not asked:
        add(head["questions"], "ANSWERS", "Questions holds no '- Q-n:' line")
    if len(asked) > 6:
        add(head.get("questions", 1), "ANSWERS", f"{len(asked)} questions: at most 6; split the rest into another investigation")
    for tag, i in asked.items():
        if tag not in answered:
            add(head.get("answers", i), "ANSWERS", f"{tag} has no answer in Answers (NOT FOUND is an answer)")
    for tag, i in answered.items():
        if tag not in asked:
            add(i, "ANSWERS", f"{tag} answers a question Questions does not ask")


def check_qa(lines, folder, add):
    """QA Report: each criterion line names a result and a Method, and a PASS cites its own saved qa/ file."""
    section, in_fence, crit_line, results, not_pass, result_pass = None, False, None, 0, [], None
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
        if in_fence:
            continue
        if line.startswith("## "):
            s = SECTION_RE.match(line)
            section = norm(s.group(2)) if s else None
            if section == "criteria results":
                crit_line = i
            continue
        if section == "result" and result_pass is None and line.strip():
            result_pass = (i, bool(re.match(r"\s*PASS\b", line)))
        if section != "criteria results" or not QA_AC_RE.match(line):
            continue
        results += 1
        q = QA_LINE_RE.match(line)
        if not q:
            add(i, "METHOD", "criterion line must read '- AC-n: PASS|FAIL|BLOCKED. Method: "
                "LIVE-API|LIVE-WEB|LIVE-MOBILE|LIVE-CLI|TEST (<class>)[ + DESIGN| + DESIGN-FLOW]. ...'")
            continue
        tag = q.group(1)
        if q.group(2) != "PASS":
            not_pass.append(tag)
            method = line.split("Method:", 1)[1].split(". ", 1)[0]
            if q.group(2) == "FAIL" and method.strip().startswith("LIVE-") and "DESIGN" not in method:
                check_repro(i, tag, line, add)
            continue
        e = QA_EVIDENCE_RE.search(line)
        paths = [p.rstrip(".") for p in QA_PATH_RE.findall(e.group(1))] if e else []
        # own files only: not qa/build-*, qa/progress.md, another criterion's file or an older round's qa/rN/
        own = re.compile(rf"qa/(?:design/)?{re.escape(tag)}[.-]")
        saved = [p for p in paths if own.match(p) and os.path.isfile(os.path.join(folder, p))]
        method = line.split("Method:", 1)[1].split(". ", 1)[0].strip()
        if not saved and method.startswith("TEST (") and re.search(r"\brun \S+ TREE [0-9a-f]{7,}", e.group(1) if e else ""):
            continue  # qa 2.1.1: a TEST criterion may cite a clean integrator run
        if not saved:
            add(i, "EVIDENCE", f"{tag} is PASS but its Evidence names no saved qa/{tag}.* or qa/design/{tag}-* "
                "file next to the report" + (f" (cited: {', '.join(paths)})" if paths else ""))
        elif "DESIGN" in line.split("Method:", 1)[1].split(". ", 1)[0] and not any(
                p.startswith(f"qa/design/{tag}-") for p in saved):
            add(i, "EVIDENCE", f"{tag} is PASS + DESIGN but cites no saved qa/design/{tag}-* file")
    if crit_line is not None and results == 0:
        add(crit_line, "MISSING", "Criteria results holds no '- AC-n:' criterion line")
    standalone = any(section == "scope" and re.match(r"\s*-\s+Criteria source:.*\bcriteria\.md\b", line)
                     for _, section, line in sections(lines))
    if standalone:
        for i, section, line in sections(lines):
            if section == "failures returned to build" and re.search(r"\bWO-\d+", line):
                add(i, "STANDALONE", "a standalone QA has no Work Orders: a failure goes to the PR author")
    not_pass += check_done_when(lines, folder, crit_line, add)
    if result_pass and result_pass[1] and not_pass:
        add(result_pass[0], "RESULT", f"Result is PASS but {', '.join(not_pass)} are not")


def check_repro(i, tag, line, add):
    """A live FAIL was run again from fresh state before it counted (qa 2.6)."""
    r = QA_REPRO_RE.search(line)
    if not r:
        add(i, "REPRO", f"{tag} is a LIVE FAIL with no 'Reproduced: 2/2' or 'Reproduced: 1/2 INTERMITTENT': "
            "run it again from fresh state before it counts (qa 2.6)")
        return
    failed, runs = int(r.group(1)), int(r.group(2))
    if runs < 2 or failed < 1 or failed > runs:
        add(i, "REPRO", f"{tag}: 'Reproduced: {failed}/{runs}' needs at least 2 runs and at least 1 failure")
    elif failed < runs and not r.group(3):
        add(i, "REPRO", f"{tag}: failed {failed} of {runs} runs, so the line says 'Reproduced: {failed}/{runs} INTERMITTENT'")


def check_done_when(lines, folder, crit_line, add):
    """QA Report: each Done-when step of the Task Card is walked, and only criteria or a later stage do it."""
    section, in_fence, steps, ac_result = None, False, {}, {}
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
        if in_fence:
            continue
        if line.startswith("## "):
            s = SECTION_RE.match(line)
            section = norm(s.group(2)) if s else None
            continue
        if section != "criteria results":
            continue
        q = QA_LINE_RE.match(line)
        if q:
            ac_result[q.group(1)] = q.group(2)
        if not QA_DW_RE.match(line):
            continue
        d = QA_DW_LINE_RE.match(line)
        if not d:
            add(i, "DONEWHEN", "Done-when line must read '- DW-n: PASS|FAIL|BLOCKED|STAGE|NOT BUILT. By: AC-n[, AC-m] | <stage> | Jorge's answer Q-n. ...'")
            continue
        steps[d.group(1)] = (i, d.group(2), d.group(3))
    not_pass = []
    task = task_steps(folder)
    marked = {t for t, x in (task or {}).items() if set_aside(x, folder)}
    for tag, (i, result, rest) in steps.items():
        if result == "NOT BUILT":
            if task is not None and tag not in marked:
                add(i, "DONEWHEN", f"{tag} is NOT BUILT but its Task Card line is not marked 'NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)': "
                    "a step set aside without Jorge is walked like any other, FAIL when not done (qa 4.2)")
                not_pass.append(tag)
            continue
        if tag in marked:
            add(i, "DONEWHEN", f"the Task Card marks {tag} NOT BUILT: walk it as '- {tag}: NOT BUILT. By: Jorge's answer Q-n.'")
            continue
        if result in ("FAIL", "BLOCKED"):
            not_pass.append(tag)
            continue
        if HANDED_OFF_RE.search(rest):
            add(i, "DONEWHEN", f"{tag} is {result} but hands the step to Jorge or the owner. "
                "A Done-when step nobody did is FAIL (qa 4.2)")
            continue
        if result == "PASS":
            by = re.search(r"By:\s*([^.]*)", rest)
            acs = re.findall(r"AC-\d+", by.group(1)) if by else []
            if not acs:
                add(i, "DONEWHEN", f"{tag} is PASS but 'By:' names no criterion that proves it")
            for ac in acs:
                if ac_result.get(ac) != "PASS":
                    add(i, "DONEWHEN", f"{tag} is PASS but {ac} is " + (ac_result[ac] if ac in ac_result else "not in Criteria results"))
    if task is not None:
        missing = [t for t in task if t not in steps]
        if missing:
            add(crit_line or 1, "DONEWHEN", f"task.md names Done-when steps {', '.join(missing)} "
                "but Criteria results has no line for them")
    return not_pass


def main(argv):
    files, limits, rest = [], [], list(argv[1:])
    while rest:
        a = rest.pop(0)
        if a == "--limit" and rest:
            limits.append(rest.pop(0))
        elif a.startswith("--limit="):
            limits.append(a.split("=", 1)[1])
        else:
            files.append(a)
    if not files:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    templates = load_templates()
    all_findings, legacy = [], []
    for path in files:
        f, is_legacy = check_file(path, templates)
        all_findings += f
        if is_legacy:
            legacy.append(path)
    for line in all_findings:
        print(line)
    for path in files:
        for line in limit_warnings(path, limits) if limits and path not in legacy else []:
            print(line)
    for path in legacy:
        print(f"{path}: LEGACY: pre-0.6.0 ICAO layout, not checked")
    if all_findings:
        print(f"RESULT: FAIL ({len(all_findings)} findings)")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
