#!/usr/bin/env python3
"""TEMPO cost: what the expensive criteria of a plan cost QA, before a person approves it.

  tempo_cost.py <task dir>

A criterion is expensive when its proof needs a device or emulator, a whole suite, repeated runs, or more than about 30
minutes. The architect says so on the criterion (triage-rubric 3.11.7):
  Cost: <runs> x <minutes> = <total> min, <what it blocks>       or       Cost: unknown, <why>
This reads the criteria from spec.md §3, else from the Work Orders' §2, else from plan.md, and prints
  MINUTES: <surface> <n> min (past runs: <n> tasks | estimate)   per surface an expensive criterion uses, all when none
  AC-n | <surface> | <runs> x <minutes> = <total> min | <what it blocks>
  AC-n | <surface> | about <n> min (estimate | past runs) | unknown: <why>
  NO COST LINE: AC-n                                             a device criterion that lacks one; it counts one run
  BAD COST LINE: AC-n says <text>                                neither form, or not where it counts; it counts one run
  WRONG SUM: AC-n says <x> min, <runs> x <minutes> is <y>        the product counts
  COST: <total> min for QA, <n> expensive criteria[, <n> with no minutes]
The minutes of a surface are the median of this machine's past first QA runs of tasks that used only that surface, per
criterion shown there. With fewer than 3 such tasks they are a fixed default, marked `estimate`.
The cost line is the `Cost:` after the criterion's `Live:` part, outside quotes and backticks. A whole sum before `Live:`
counts too. Any other cost (runs, minutes, `unknown`) that stands outside double quotes is a BAD COST LINE: only the words a
screen shows are none.
Exit 0; 1 when a cost line is missing, cannot be read or its sum is wrong; 2 on a usage error. It reads the store and writes nothing: a
store it cannot read only means the defaults.
"""
import argparse
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else; without one the defaults still answer
    import tempo_python  # noqa: E402
    tempo_python.switch(required=False)
import tempo_spec_slice  # noqa: E402
import tempo_state  # noqa: E402
import tempo_usage  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

DEFAULTS = {"API": 3, "CLI": 3, "WEB": 6, "ANDROID": 15, "IOS": 15}  # minutes for one criterion, the app's start shared
DEVICES = ("ANDROID", "IOS")
ENOUGH = 3  # tasks before a median counts
SURFACE = re.compile(r"\bLive:\s*(API|WEB|ANDROID|IOS|CLI|NONE)\b")
COST = re.compile(r"\bCost:\s*(.+?)(?=\s+(?:Design|Test|Live):|$)", re.S)
# A double quote opens before a word and closes after one, so an inch mark is none; nor does a pair reach over a `. Cost:`.
SAID = r"(?<!\w)\"(?=\S)(?:(?![.;]\s+Cost:)[^\"])*(?<=\S)\"|\u201c(?:(?![.;]\s+Cost:)[^\u201d])*\u201d"
QUOTE, SAID = re.compile(SAID + r"|`(?:(?![.;]\s+Cost:)[^`])*`"), re.compile(SAID)
LIKE = re.compile(r"\bCost:\s*(?i:unknown\b|~?\d[\d.,]*\s*(?:(?:runs?|times|min\w*|h|hours?)\b|[x\u00d7=]|[,.;](?:\s|$)|$))")
SUM = re.compile(r"(\d+)\s*[x\u00d7]\s*(\d+(?:\.\d+)?)\s*(?:min\w*)?\s*=\s*(\d+(?:\.\d+)?)\s*min\w*[,.;:]?\s*(.*)", re.S | re.I)


def criteria(d):
    """{tag: its text} from the first document of the task that defines criteria."""
    for paths, number in (([d / "spec.md"], 3), (sorted(d.glob("wo-*.md")), 2), ([d / "plan.md"], None)):
        out = {}
        for p in paths:
            if not p.is_file():
                continue
            lines = p.read_text(encoding="utf-8").splitlines()
            span = tempo_spec_slice.section(lines, number) if number else (0, len(lines))
            for tag, i, j, hole in tempo_spec_slice.blocks(lines, *span) if span else []:
                if not hole:
                    out.setdefault(tag, " ".join(x.strip() for x in lines[i:j]))
        if out:
            return out
    return {}


def cost(text):
    """(the words after a criterion's `Cost:` or None, whether they stand where a cost line does). One before the `Live:`
    part counts only when it is a whole sum."""
    blank = lambda m: "_" * len(m.group(0))  # noqa: E731
    bare = QUOTE.sub(blank, text)
    live = SURFACE.search(bare)
    after = COST.search(bare, live.end()) if live else None
    found = after or next((m for m in COST.finditer(bare, 0, live.start() if live else len(bare)) if SUM.match(text[m.start(1):m.end(1)])), None)
    if found:
        return text[found.start(1):found.end(1)].strip(), True
    stray = LIKE.search(SAID.sub(blank, text))
    return (COST.match(text, stray.start())[1].strip(), False) if stray else (None, False)


def surface(text):
    m = SURFACE.search(text)
    return m.group(1) if m else "NONE"


def past():
    """{surface: (minutes, tasks)} from the first QA run of each past task whose live criteria use one surface."""
    found = {}
    try:
        tasks = tempo_state.agent_runs()
    except (tempo_state.StoreError, tempo_state.NotImported, OSError):
        return {}
    for t in tasks:
        qa = next((r for r in t["runs"] if r["role"] == "qa" and r["started_at"] and r["ended_at"]), None)
        if not qa or not t["folder"]:
            continue
        try:
            shown = [s for s in map(surface, criteria(Path(t["folder"])).values()) if s != "NONE"]
        except (OSError, UnicodeDecodeError):
            continue
        if len(set(shown)) == 1:
            minutes = (tempo_usage._epoch(qa["ended_at"]) - tempo_usage._epoch(qa["started_at"])) / 60
            found.setdefault(shown[0], []).append(minutes / len(shown))
    return {s: (max(1, round(statistics.median(v))), len(v)) for s, v in found.items() if len(v) >= ENOUGH}


def plain(n):
    return f"{n:g}"


def report(d):
    """(the lines to print, whether a cost line is missing or wrong)."""
    known, rows, notes, used, total, blank = past(), [], [], [], 0, 0
    each = lambda s: known.get(s, (DEFAULTS.get(s, 0), 0))
    for tag, text in criteria(d).items():
        at, (words, placed) = surface(text), cost(text)
        if words is None and at not in DEVICES:
            continue
        used.append(at)
        said = SUM.match(words) if placed else None
        if said:
            runs, one, claimed = int(said.group(1)), float(said.group(2)), float(said.group(3))
            if abs(runs * one - claimed) > 0.5:
                notes.append(f"WRONG SUM: {tag} says {plain(claimed)} min, {runs} x {plain(one)} is {plain(runs * one)}")
            rows.append(f"{tag} | {at} | {runs} x {plain(one)} = {plain(runs * one)} min | {said.group(4).strip() or '-'}")
            total += runs * one
            continue
        minutes, tasks = each(at)
        blank += not minutes
        total += minutes
        about = f"about {minutes} min ({'past runs' if tasks else 'estimate'})" if minutes else "no minutes known"
        unknown = re.match(r"(?i)unknown\b[,:;]?\s*(.*)", words, re.S) if placed else None
        rows.append(f"{tag} | {at} | {about} | " + ("no cost line" if words is None else f"unknown: {unknown[1]}" if unknown else "cost line not read"))
        if words is None:
            notes.append(f"NO COST LINE: {tag}")
        elif not unknown:
            notes.append(f"BAD COST LINE: {tag} says {words[:80]}")
    head = []
    for s in [s for s in DEFAULTS if s in used or not used]:
        minutes, tasks = each(s)
        head.append(f"MINUTES: {s} {minutes} min ({f'past runs: {tasks} tasks' if tasks else 'estimate'})")
    end = f"COST: {plain(total)} min for QA, {len(rows)} expensive criteria" + (f", {blank} with no minutes" if blank else "")
    return [*head, *rows, *notes, end], bool(notes)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    a = p.parse_args(argv)
    d = Path(a.dir).resolve()
    if not d.is_dir():
        print(f"ERROR no such folder: {d}", file=sys.stderr)
        return 2
    lines, wrong = report(d)
    print("\n".join(lines))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
