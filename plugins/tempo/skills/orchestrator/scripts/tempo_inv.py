#!/usr/bin/env python3
"""TEMPO investigations as input to a later task (orchestrator 1.0.8, 13).

`/tempo:investigate` answers numbered questions about the code in `.tempo/<inv-id>/investigation.md` and changes
nothing. A later `/tempo:feature`, `/tempo:bug` or `/tempo:plan` takes those answers only with `--from <inv-id>`.
The answers were read at the investigation's base commit, so a fact about a file that changed since is stale: this
script says which. It reads only; `tempo_state.py` records `from` in the state.

Usage: tempo_inv.py <command> ...
  find   <tempo-root> --ticket KEY   the investigations of a ticket, newest first (folders INV-<KEY>, INV-<KEY>-2 ...)
                                     Prints one `INV: <id> <status> <base commit> <dir>` line each, or `INV: NIL`.
  check  <inv-dir> --repo R --head H whether a task can build on <inv-dir>, and which answers are stale at H.
                                     Prints
                                       FROM: <id> FRESH <base>                  base is H, or no cited file changed
                                       FROM: <id> STALE <base>..<H> <n> commits  then one line per stale answer:
                                       STALE: Q-n <path>                        a file the answer cites changed, moved or went away
                                       FROM: <id> NOT-READY <why>               not an INV task, not DONE, no
                                                                                investigation.md, or a base git
                                                                                cannot read (exit 3)
Exit 0 ok, 1 usage or git error, 3 not ready.

Standard library only, plus `git`.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

ANSWER = re.compile(r"^\s*-\s+(Q-\d+):\s+(FACT|INFERENCE|NOT FOUND)\b(.*)$")
# `path:line`: repo-relative or absolute (a base-read worktree's path), with or without an extension (Makefile:12)
CITED = re.compile(r"(?<![\w/.:@+-])(/?(?:[\w.@+-]+/)*[\w.@+-]+):\d+")
SECTION = re.compile(r"^##\s+(\d+)\s+(.+?)\s*$")


def state(d):
    return tempo_state.read(d)


def find(root, key, skipped=None):
    """The investigations of `key` under `root`. `skipped`, a list, gets the NotImported of each folder whose old files
    the store does not know."""
    tempo_state.require_import()
    root = Path(root)
    hits = []
    for d in root.glob(f"INV-{key}*"):
        if not (d.name == f"INV-{key}" or re.fullmatch(rf"INV-{re.escape(key)}-\d+", d.name)):
            continue
        try:
            st = state(d)
        except tempo_state.NotImported as e:
            if skipped is not None:
                skipped.append(e)
            continue
        if st and st.get("flow") == "INV":
            hits.append((st.get("started") or "", d, st))
    hits.sort(key=lambda h: h[0], reverse=True)
    return [(d, st) for _, d, st in hits]


def cited(text):
    """{Q-n: [paths]} from §5 Answers: each `path:line` an answer's evidence names."""
    out, section = {}, None
    for line in text.splitlines():
        s = SECTION.match(line)
        if s:
            section = s.group(2).strip().lower()
            continue
        if section != "answers":
            continue
        m = ANSWER.match(line)
        if m:
            paths = [p[2:] if p.startswith("./") else p for p in CITED.findall(m.group(3))]
            out[m.group(1)] = list(dict.fromkeys(paths))
    return out


def touched(path, changed):
    """The changed repo-relative path a cited path names, or None. An absolute path (the investigator read a
    base-read worktree, which lives anywhere) names the changed path it ends with."""
    if not path.startswith("/"):
        return path if path in changed else None
    hits = [c for c in changed if path.endswith("/" + c)]
    return max(hits, key=len) if hits else None


def git(repo, *args):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return p.returncode, p.stdout


def check(d, repo, head):
    d = Path(d)
    st = state(d)
    tid = (st or {}).get("task") or d.name
    if not st or st.get("flow") != "INV":
        return 3, [f"FROM: {tid} NOT-READY not an investigation task (no state.json with flow INV)"]
    if st.get("status") != "DONE":
        return 3, [f"FROM: {tid} NOT-READY status {st.get('status')}: finish it first (/tempo:resume {tid})"]
    doc = d / "investigation.md"
    if not doc.is_file():
        return 3, [f"FROM: {tid} NOT-READY no investigation.md"]
    base = st.get("base_commit") or ""
    if base == head or (base and head.startswith(base)) or (base and base.startswith(head)):
        return 0, [f"FROM: {tid} FRESH {base[:10]}"]
    code, out = git(repo, "rev-list", "--count", f"{base}..{head}")
    if code != 0:
        return 3, [f"FROM: {tid} NOT-READY base {base[:10] or 'NIL'} is not in {repo}: fetch it, or investigate again"]
    commits = int(out.strip() or 0)
    # --no-renames: a moved or renamed file lists its old path too (as deleted), so an answer citing it is stale
    code, out = git(repo, "diff", "--no-renames", "--name-only", f"{base}..{head}")
    if code != 0:
        return 1, [f"ERROR: git diff {base[:10]}..{head[:10]} failed"]
    changed = set(out.splitlines())
    stale = []
    for q, paths in cited(doc.read_text(encoding="utf-8", errors="replace")).items():
        for p in paths:
            hit = touched(p, changed)
            if hit and (q, hit) not in stale:
                stale.append((q, hit))
    if not stale:
        return 0, [f"FROM: {tid} FRESH {base[:10]} ({commits} commits since, none touches a cited file)"]
    return 0, [f"FROM: {tid} STALE {base[:10]}..{head[:10]} {commits} commits"] + [f"STALE: {q} {p}" for q, p in stale]


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    ap = argparse.ArgumentParser(prog="tempo_inv.py", description="TEMPO investigations as input to a later task")
    sp = ap.add_subparsers(dest="cmd", required=True)
    f = sp.add_parser("find"); f.add_argument("root"); f.add_argument("--ticket", required=True)
    c = sp.add_parser("check"); c.add_argument("dir"); c.add_argument("--repo", required=True); c.add_argument("--head", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "find":
        skipped = []
        hits = find(a.root, a.ticket, skipped)
        for d, st in hits:
            print(f"INV: {st.get('task') or d.name} {st.get('status')} {(st.get('base_commit') or 'NIL')[:10]} {d.as_posix()}")
        for e in skipped:
            print(f"NOT IMPORTED: {e}")
        if not hits:
            print("INV: NIL")
        return 0
    code, lines = check(a.dir, a.repo, a.head)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
