#!/usr/bin/env python3
"""Promote develop to main: one version bump per changed plugin, one release.

Work lands on `develop` with no version change; a promotion is the only place a
plugin's version moves. See README "Releases" and .claude/skills/promote.

Subcommands (run from anywhere in the repo):

  plan                       Check the branches and print what a promotion would ship:
                             per plugin the commits since main, the bump and the next
                             version, and its CHANGELOG `Unreleased` section. Changes nothing.
  sync                       Merge origin/main into develop (when main got commits that
                             develop lacks, e.g. a hotfix or an old PR into main). Local only.
  apply --title P=TITLE ...  Bump each changed plugin, rename its `## Unreleased` heading to
        [--bump P=patch|minor|major] [--notes P=FILE]
                             `## TITLE (X.Y.Z)` above a fresh `## Unreleased`, commit that on
                             develop, merge develop into main with --no-ff, and fast-forward
                             develop to main. Local only: push with
                             `git push origin develop main` afterwards.

Exit codes: 0 ok, 1 refused (the message says why), 2 usage.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           check=True).stdout.strip())
DEV, MAIN = "develop", "main"


def git(*args, check=True):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"REFUSED: git {' '.join(args)} failed:\n{r.stderr.strip()}")
    return r.stdout.strip()


def refuse(msg):
    print(f"REFUSED: {msg}")
    sys.exit(1)


def plugins():
    out = []
    for manifest in sorted(ROOT.glob("plugins/*/.claude-plugin/plugin.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        out.append({"name": data["name"], "dir": manifest.parent.parent, "manifest": manifest,
                    "version": data["version"]})
    return out


def preflight(need_synced=True):
    if git("status", "--porcelain"):
        refuse("the working tree has changes; commit or stash them first")
    git("fetch", "-q", "origin", DEV, MAIN)
    for b in (DEV, MAIN):
        if not git("rev-parse", "-q", "--verify", f"refs/heads/{b}", check=False):
            git("branch", "-q", "--track", b, f"origin/{b}")
        if git("rev-parse", b) != git("rev-parse", f"origin/{b}"):
            refuse(f"local {b} differs from origin/{b}; pull or push it first "
                   f"(git switch {b} && git pull --ff-only)")
    behind = git("rev-list", f"{DEV}..{MAIN}")
    if need_synced and behind:
        n = len(behind.splitlines())
        print(f"MAIN-AHEAD: main has {n} commit(s) that develop lacks:")
        print(git("log", "--oneline", f"{DEV}..{MAIN}"))
        refuse("run `scripts/promote.py sync` first, then plan again")
    return behind


def commits_for(plugin):
    rel = plugin["dir"].relative_to(ROOT).as_posix()
    log = git("log", "--no-merges", "--format=%H%x1f%s%x1f%b%x1e", f"{MAIN}..{DEV}", "--", rel)
    out = []
    for rec in filter(None, (r.strip() for r in log.split("\x1e"))):
        sha, subject, body = (rec.split("\x1f") + ["", ""])[:3]
        out.append({"sha": sha[:7], "subject": subject, "body": body})
    return out


def bump_kind(commits, version):
    major = int(version.split(".")[0])
    breaking = any(re.match(r"^\w+(\([^)]*\))?!:", c["subject"]) or "BREAKING CHANGE" in c["body"]
                   for c in commits)
    if breaking:
        return "major" if major >= 1 else "minor"
    if any(re.match(r"^feat(\([^)]*\))?:", c["subject"]) for c in commits):
        return "minor"
    return "patch"


def next_version(version, kind):
    a, b, c = (int(x) for x in version.split("."))
    return {"major": f"{a + 1}.0.0", "minor": f"{a}.{b + 1}.0", "patch": f"{a}.{b}.{c + 1}"}[kind]


def changelog(plugin):
    p = plugin["dir"] / "CHANGELOG.md"
    return p if p.exists() else None


def unreleased(path):
    """(start, end, body) of the `## Unreleased` section's lines, or None."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.strip() == "## Unreleased":
            j = i + 1
            while j < len(lines) and not lines[j].startswith("## "):
                j += 1
            return i, j, "".join(lines[i + 1:j]).strip()
    return None


def build_plan(overrides=None):
    overrides = overrides or {}
    out = []
    for p in plugins():
        commits = commits_for(p)
        if not commits:
            continue
        kind = overrides.get(p["name"]) or bump_kind(commits, p["version"])
        cl = changelog(p)
        sec = unreleased(cl) if cl else None
        out.append({**p, "commits": commits, "kind": kind, "next": next_version(p["version"], kind),
                    "changelog": cl, "unreleased": sec[2] if sec else None, "has_heading": bool(sec)})
    return out


def cmd_plan(args):
    preflight()
    plan = build_plan(parse_pairs(args.bump, "--bump"))
    if not plan:
        print("NOTHING: develop has no plugin changes that main lacks")
        return 0
    for p in plan:
        print(f"PLUGIN {p['name']} {p['version']} -> {p['next']} ({p['kind']}, {len(p['commits'])} commit(s))")
        for c in p["commits"]:
            print(f"  {c['sha']} {c['subject']}")
        if p["changelog"]:
            rel = p["changelog"].relative_to(ROOT)
            if not p["has_heading"]:
                print(f"  CHANGELOG {rel}: no `## Unreleased` heading")
            elif not p["unreleased"]:
                print(f"  CHANGELOG {rel}: `## Unreleased` is EMPTY (apply needs --notes {p['name']}=FILE)")
            else:
                print(f"  CHANGELOG {rel} Unreleased:")
                for line in p["unreleased"].splitlines():
                    print(f"    {line}")
        else:
            print("  CHANGELOG none (version bump only)")
    others = git("log", "--no-merges", "--oneline", f"{MAIN}..{DEV}", "--", ".", ":(exclude)plugins")
    if others:
        print("REPO (outside plugins/, ships with the merge, no version):")
        for line in others.splitlines():
            print(f"  {line}")
    return 0


def cmd_sync(_args):
    behind = preflight(need_synced=False)
    if not behind:
        print("IN-SYNC: develop already holds every commit of main")
        return 0
    if git("branch", "--show-current") != DEV:
        git("switch", "-q", DEV)
    # develop's Unreleased lines, read before the merge: git can merge a CHANGELOG without a
    # conflict and still file them under the heading main released, so each CHANGELOG is
    # rebuilt as main's copy with develop's Unreleased section on top.
    pending = {}
    for p in plugins():
        cl = changelog(p)
        if cl:
            sec = unreleased(cl)
            text = cl.read_text(encoding="utf-8")
            m = re.search(r"(?m)^## ", text)
            pending[cl.relative_to(ROOT).as_posix()] = (sec[2] if sec else "", text[:m.start()] if m else text)
    r = subprocess.run(["git", "merge", "--no-ff", "--no-commit", MAIN], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0 and "Automatic merge failed" not in r.stdout + r.stderr:
        print(r.stdout + r.stderr)
        refuse("git merge main failed")
    for rel, (body, preamble) in pending.items():
        main_text = git("show", f"{MAIN}:{rel}", check=False)
        if not main_text:
            continue
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        if re.search(r"(?m)^(<<<<<<<|>>>>>>>) ", text):
            # conflicted: develop's preamble, then main's entries; develop's lines go on top below
            m = re.search(r"(?m)^## ", main_text)
            text = preamble + (main_text[m.start():] if m else "") + "\n"
            print(f"CHANGELOG {rel}: conflicted, kept develop's preamble and main's entries; "
                  "re-add any develop edit to an older entry by hand")
        elif body and body in text:
            text = text.replace(body + "\n\n", "", 1) if body + "\n\n" in text else text.replace(body, "", 1)
        path.write_text(text, encoding="utf-8")
        while (sec := unreleased(path)) and sec[2] == "":
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            del lines[sec[0]:sec[1]]
            path.write_text("".join(lines), encoding="utf-8")
        if unreleased(path):
            refuse(f"{rel} still holds a `## Unreleased` with lines develop did not have; fix it by hand")
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        block = ["## Unreleased\n", "\n"] + ([body + "\n", "\n"] if body else [])
        first = next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))
        lines[first:first] = block
        path.write_text("".join(lines), encoding="utf-8")
        git("add", rel)
        print(f"CHANGELOG {rel}: develop's Unreleased lines kept on top, above main's releases")
    conflicts = git("diff", "--name-only", "--diff-filter=U")
    if conflicts:
        print(conflicts)
        refuse("the merge has conflicts in the files above; resolve them on develop, "
               "`git commit --no-edit`, then plan again (a plugin.json: take main's version)")
    git("commit", "-q", "-m", "Merge main into develop")
    print(f"SYNCED: merged {len(behind.splitlines())} commit(s) of main into develop (local; push develop)")
    return 0


def parse_pairs(items, flag):
    out = {}
    for item in items or []:
        if "=" not in item:
            print(f"USAGE: {flag} takes PLUGIN=VALUE, got {item!r}")
            sys.exit(2)
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def cmd_apply(args):
    preflight()
    bumps = parse_pairs(args.bump, "--bump")
    for k, v in bumps.items():
        if v not in ("patch", "minor", "major"):
            print(f"USAGE: --bump {k}={v}: use patch, minor or major")
            return 2
    titles = parse_pairs(args.title, "--title")
    notes = parse_pairs(args.notes, "--notes")
    plan = build_plan(bumps)
    if not plan:
        print("NOTHING: develop has no plugin changes that main lacks")
        return 0
    names = {p["name"] for p in plan}
    for k in [*titles, *notes, *bumps]:
        if k not in names:
            refuse(f"{k} has no changes to promote (changed: {', '.join(sorted(names))})")
    for p in plan:
        if p["changelog"] and not titles.get(p["name"], "").strip():
            refuse(f"--title {p['name']}=... is required: its CHANGELOG heading reads `## <title> ({p['next']})`")
        if p["changelog"] and not p["unreleased"] and p["name"] not in notes:
            refuse(f"{p['name']}'s `## Unreleased` is empty: write the entries and pass --notes {p['name']}=FILE")

    original = git("branch", "--show-current")
    git("switch", "-q", DEV)
    for p in plan:
        data = json.loads(p["manifest"].read_text(encoding="utf-8"))
        data["version"] = p["next"]
        p["manifest"].write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if p["changelog"]:
            write_changelog(p, titles[p["name"]].strip(), notes.get(p["name"]))
        git("add", str(p["manifest"]), *([str(p["changelog"])] if p["changelog"] else []))
    summary = ", ".join(f"{p['name']} {p['next']}" for p in plan)
    git("commit", "-q", "-m", f"chore(release): {summary}")
    git("switch", "-q", MAIN)
    git("merge", "--no-ff", "-q", "-m", f"release: {summary}", DEV)
    git("switch", "-q", DEV)
    git("merge", "--ff-only", "-q", MAIN)
    if original and original not in (DEV,):
        git("switch", "-q", original)
    print(f"RELEASED (local): {summary}")
    print(f"  main    {git('rev-parse', '--short', MAIN)}")
    print(f"  develop {git('rev-parse', '--short', DEV)} (same commit)")
    print("PUSH: git push origin develop main")
    return 0


def write_changelog(p, title, notes_file):
    path = p["changelog"]
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    sec = unreleased(path)
    body = Path(notes_file).read_text(encoding="utf-8").strip() if notes_file else sec[2]
    block = ["## Unreleased\n", "\n", f"## {title} ({p['next']})\n", "\n", body + "\n", "\n"]
    if sec:
        start, end, _ = sec
        lines[start:end] = block
    else:
        first = next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))
        lines[first:first] = block
    path.write_text("".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("plan")
    sp.add_argument("--bump", action="append")
    sub.add_parser("sync")
    sa = sub.add_parser("apply")
    sa.add_argument("--title", action="append")
    sa.add_argument("--bump", action="append")
    sa.add_argument("--notes", action="append")
    args = ap.parse_args()
    return {"plan": cmd_plan, "sync": cmd_sync, "apply": cmd_apply}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
