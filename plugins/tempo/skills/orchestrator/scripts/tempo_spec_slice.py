#!/usr/bin/env python3
"""TEMPO spec slice: copy each criterion from the Spec into the Work Order that owns it, word for word.

  tempo_spec_slice.py <task dir> [--check]

The architect writes a line `- {{AC-n}}` in an order's §2 Criteria where the criterion goes; this fills it from
`spec.md` §3 (its line and the indented lines under it). Run it again after the Spec was amended: every criterion an
order already holds is replaced by the Spec's text of today. --check writes nothing.
Orders are wo-*.md in the task folder, and in its slices <task>-s<n>/ when the task was split.
Prints FILLED <order>: <tags> and UPDATED <order>: <tags>, then
  SLICE: OK <n> criteria in <n> orders       exit 0
  SLICE: FAIL and before it, one per line    exit 1
    MISSING AC-n      no order holds it
    TWICE AC-n: ...   more than one order holds it
    UNKNOWN AC-n: ... an order holds or names a tag the Spec lacks
    STALE AC-n: ...   (--check) an order's text differs from the Spec's
A task with no spec.md (S lane, bug flow) prints SLICE: NIL and exits 0. Standard library only.
"""
import argparse
import re
import sys
from pathlib import Path

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

DEF = re.compile(r"^\s*[-*]\s+\[(AC-\d+)\]")
HOLE = re.compile(r"^\s*(?:[-*]\s+)?\{\{\s*(AC-\d+)\s*\}\}\s*$")


def section(lines, number):
    """(first, end) line indexes of the body of `## <number> ...`, or None."""
    start = next((i for i, x in enumerate(lines) if re.match(rf"##\s+{number}\s", x)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start + 1, end


def blocks(lines, first, end):
    """[(tag, from, to, is a placeholder)] for each criterion: its line and the indented lines right under it."""
    out, i = [], first
    while i < end:
        m, hole = DEF.match(lines[i]), HOLE.match(lines[i])
        j = i + 1
        if m:
            while j < end and lines[j].strip() and lines[j][0] in " \t" and not DEF.match(lines[j]):
                j += 1
        if m or hole:
            out.append(((m or hole).group(1), i, j, bool(hole)))
        i = j
    return out


def run(d, check):
    spec = d / "spec.md"
    if not spec.is_file():
        print("SLICE: NIL (no spec.md)")
        return 0
    lines = spec.read_text(encoding="utf-8").splitlines()
    where = section(lines, 3)
    if not where:
        print("SLICE: FAIL (spec.md has no §3)")
        return 1
    source = {}
    for tag, i, j, hole in blocks(lines, *where):
        if not hole:
            source.setdefault(tag, lines[i:j])
    orders = sorted(d.glob("wo-*.md"))
    for s in sorted(d.parent.glob(f"{d.name}-s*")):
        if re.fullmatch(re.escape(d.name) + r"-s\d+", s.name):
            orders += sorted(s.glob("wo-*.md"))
    bad, held = [], {}
    for order in orders:
        name = order.name if order.parent == d else f"{order.parent.name}/{order.name}"
        text = order.read_text(encoding="utf-8")
        body = text.splitlines()
        span = section(body, 2)
        if not span:
            bad.append(f"NO CRITERIA SECTION {name}")
            continue
        filled, updated = [], []
        for tag, i, j, hole in reversed(blocks(body, *span)):
            held.setdefault(tag, []).append(name)
            if tag not in source:
                bad.append(f"UNKNOWN {tag}: {name}")
            elif body[i:j] != source[tag]:
                (filled if hole else updated).insert(0, tag)
                body[i:j] = source[tag]
        if check:
            bad += [f"STALE {t}: {name}" for t in filled + updated]
        elif filled or updated:
            order.write_text("\n".join(body) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
            for word, tags in (("FILLED", filled), ("UPDATED", updated)):
                if tags:
                    print(f"{word} {name}: {' '.join(tags)}")
    bad += [f"TWICE {t}: {' '.join(names)}" for t, names in held.items() if len(names) > 1]
    bad += [f"MISSING {t}" for t in source if t not in held]
    for x in bad:
        print(x)
    print("SLICE: FAIL" if bad else f"SLICE: OK {len(source)} criteria in {len(orders)} orders")
    return 1 if bad else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--check", action="store_true")
    a = p.parse_args(argv)
    d = Path(a.dir).resolve()
    if not d.is_dir():
        print(f"ERROR no such folder: {d}", file=sys.stderr)
        return 2
    return run(d, a.check)


if __name__ == "__main__":
    sys.exit(main())
