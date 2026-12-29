#!/usr/bin/env python3
"""TEMPO spec slice: copy each criterion from the Spec into the Work Order that owns it, word for word, and refuse a file
that two orders would change.

  tempo_spec_slice.py <task dir> [--check]

The architect writes a line `- {{AC-n}}` in an order's §2 Criteria where the criterion goes; this fills it from
`spec.md` §3 (its line and the indented lines under it). Run it again after the Spec was amended: every criterion an
order already holds is replaced by the Spec's text of today. --check writes nothing.
Orders are wo-*.md in the task folder, and in its slices <task>-s<n>/ when the task was split.
It also reads the paths of every order's §3 IN; a folder or a glob counts for each file it covers. Two orders of one task
folder never share a file, whatever they depend on, except a doc when one of them depends `(start)` on the other. Slices
build one after the other, so two slices may.
Prints FILLED <order>: <tags> and UPDATED <order>: <tags>, then
  SLICE: OK <n> criteria in <n> orders       exit 0
  SLICE: FAIL and before it, one per line    exit 1
    MISSING AC-n      no order holds it
    TWICE AC-n: ...   more than one order holds it
    UNKNOWN AC-n: ... an order holds or names a tag the Spec lacks
    STALE AC-n: ...   (--check) an order's text differs from the Spec's
    SLICE: FAIL | <path> is in WO-01 and WO-02
A task with no spec.md (S lane, bug flow) prints SLICE: NIL and exits 0, once its orders share no file. Standard library
only.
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


# ---------- one file, one order ----------

DOC = re.compile(r"\.(?:md|mdx|rst|adoc|txt)$", re.I)
NAMES = re.compile(r"(?:Make|Docker|Gem|Pod|Proc|Jenkins|Brew|Rake|Just)file|LICENSE|CODEOWNERS")  # files with no extension
BARE = re.compile(r"[^\s,;`]*(?:\{[^{}\s]*\}[^\s,;`]*)+|[^\s,;`]+")
FILE = re.compile(r"(?!(?:e\.g|i\.e)$)[\w@()\[\]{},*?+~-][^\s]*\.[A-Za-z][\w]{0,9}$|[\w.-]*\*[^\s]*$")


def expand(path):
    """The paths of a pattern: each `{a,b}` choice, and `**/` as no folder or as any."""
    m = re.search(r"\{([^{}]*,[^{}]*)\}", path)
    if m:
        return [x for part in m.group(1).split(",") for x in expand(path[:m.start()] + part.strip() + path[m.end():])]
    i = path.find("**/")
    return [path[:i] + x for x in expand(path[i + 3:])] + [path[:i] + "**/" + x for x in expand(path[i + 3:])] if i >= 0 else [path]


def scope(text):
    """The paths of a Work Order's §3 IN, in the order they stand. Words that are no path are left out."""
    lines = text.splitlines()
    span = section(lines, 3)
    out, inside = [], False
    for line in lines[slice(*span)] if span else []:
        m = re.match(r"\s*[-*]\s+\**([A-Z]{2,})\**\s*:\**", line)
        if m:
            inside = m.group(1) == "IN"
            line = line[m.end():]
        if not inside:
            continue
        for m in re.finditer(r"`([^`]+)`|" + BARE.pattern, line):
            quoted = m.group(1) is not None
            before = line[:m.start()]
            aside = re.search(r"\s\([^()]*$", before) is not None  # a note in brackets: only a full path counts there
            word = m.group(0).strip("`").strip(",;:").strip()
            if not quoted:
                word = word.rstrip(".")
                word = word[1:].rstrip(")") if word.startswith("(") and "/(" not in word else word
                word = word[:-1] if word.count(")") > word.count("(") else word
            word = re.sub(r":\d+(?:-\d+)?$", "", word)
            if not word or re.search(r"\s|://", word) or re.search(r"\b(?:not|except|excluding|without|but)\s*`?$", before, re.I):
                continue
            whole = "/" in word and (quoted or word.endswith("/") or "*" in word or word.count("/") > 1
                                         or FILE.search(word))
            if whole or (not aside and (NAMES.fullmatch(word) or FILE.fullmatch(word))):
                out.append(re.sub(r"^(?:\./)+", "", word))
    return list(dict.fromkeys(out))


def meet(a, b):
    """Whether one file can match both patterns: `*` and `?` stay inside a folder, `**` does not, the rest is literal."""
    cut = lambda p: re.findall(r"\*\*|.", p)
    a, b, seen, todo = cut(a), cut(b), set(), [(0, 0)]
    while todo:
        at = todo.pop()
        if at in seen:
            continue
        seen.add(at)
        i, j = at
        if i == len(a) and j == len(b):
            return True
        x, y = a[i] if i < len(a) else None, b[j] if j < len(b) else None
        if x in ("*", "**"):
            todo.append((i + 1, j))
        if y in ("*", "**"):
            todo.append((i, j + 1))
        if x is None or y is None:
            continue
        wild = [w for w in (x, y) if w in ("*", "**", "?")]
        char = next((c for c in (x, y) if c not in ("*", "**", "?")), "x")
        if (x == y or wild) and not (char == "/" and any(w != "**" for w in wild)):
            todo.append((i if x in ("*", "**") else i + 1, j if y in ("*", "**") else j + 1))
    return False


def covers(path):
    """The patterns a path of an IN stands for: itself, and what is under it when it is a folder."""
    out = []
    for p in expand(path):
        if p.endswith("/"):
            out.append(p + "**")
        elif re.search(r"\.\w+$|\*$", p) or NAMES.fullmatch(p.rpartition("/")[2]):
            out.append(p)
        else:
            out += [p, p + "/**"]
    return out


def shared(orders):
    """The FAIL line of each path that two orders of one folder would change."""
    name = lambda p: re.sub(r"(?i)^wo-", "WO-", p.stem)
    texts = {p: p.read_text(encoding="utf-8") for p in orders}
    starts = {}
    for p, text in texts.items():
        m = re.search(r"Depends on:([^\u00b7\n]*)", text)
        starts[name(p)] = {f"WO-{n}" for n in re.findall(r"WO-(\d+)\s*\(start\)", m.group(1) if m else "")}

    def after(a, b, seen=()):
        return b in starts.get(a, ()) or any(after(x, b, (*seen, a)) for x in starts.get(a, ()) if x not in seen)

    ins, out = {p: [(x, covers(x)) for x in scope(text)] for p, text in texts.items()}, []
    for k, p in enumerate(orders):
        for q in orders[k + 1:]:
            for x, xs in ins[p]:
                for y, ys in ins[q]:
                    if not any(meet(s, t) for s in xs for t in ys):
                        continue
                    one = y if ys == [y] and "*" not in y else x  # the one that names the file
                    if DOC.search(one) and (after(name(p), name(q)) or after(name(q), name(p))):
                        continue
                    line = f"SLICE: FAIL | {one} is in {name(p)} and {name(q)}"
                    out += [] if line in out else [line]
    return out


def run(d, check):
    folders = [d] + [s for s in sorted(d.parent.glob(f"{d.name}-s*")) if re.fullmatch(re.escape(d.name) + r"-s\d+", s.name)]
    twice = [f"{line} ({f.name})" if f != d else line for f in folders for line in shared(sorted(f.glob("wo-*.md")))]
    spec = d / "spec.md"
    if not spec.is_file():
        print("\n".join(twice) or "SLICE: NIL (no spec.md)")
        return 1 if twice else 0
    lines = spec.read_text(encoding="utf-8").splitlines()
    where = section(lines, 3)
    if not where:
        print("SLICE: FAIL (spec.md has no §3)")
        return 1
    source = {}
    for tag, i, j, hole in blocks(lines, *where):
        if not hole:
            source.setdefault(tag, lines[i:j])
    orders = [p for f in folders for p in sorted(f.glob("wo-*.md"))]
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
    bad += twice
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
