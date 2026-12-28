#!/usr/bin/env python3
"""TEMPO base: bring the local base branch up to its remote before a task reads or builds on it.

On 2026-11-03 a /tempo:plan run in xipp explored and planned on a local `develop`
that was 51 commits behind origin/develop. Nothing fetched first, so the whole plan
was done against month-old code and had to be thrown away. Every TEMPO command now
runs `sync` on each repo it works in before triage reads any code.

`sync` fetches the base branch from its remote and fast-forwards the local branch:
  - not checked out anywhere: the ref moves (`git update-ref`, old value checked)
  - checked out in a worktree: `git merge --ff-only` there; git refuses when local
    changes would be overwritten, and then the script stops instead
It never merges, rebases, resets, stashes or pushes. Anything that is not a clean
fast-forward stops the run with the reason:
  - the fetch fails (network, auth, unknown branch)
  - the local branch has commits the remote lacks (ahead or diverged)
  - the checkout that holds the branch cannot fast-forward
With no remote at all the local branch is used as it is (a local-only repo).
`--offline` skips the fetch on purpose and says how far behind the last-known
remote ref the branch is.

It also reports where the repo's own checkout stands, because scouts read files
from it: CHECKOUT says whether that working tree is the base head.

Two more commands serve a task branch that moved onto a newer base (orchestrator 3.9 and 3.12.1), however it moved.
`moved` lists the files a retest covers: those both sides changed. The task's side is <old base>..<from>, the base's is
<old base>..<base>; the old base is the recorded --old-base, or where the two meet when that is newer. It also writes the
move into <task>/base-moves.jsonl, from which the next integrate goes on. `carry` keeps the last QA PASS over a move that
touched no criterion: it appends the move to <task>/stamp-moves.txt, which the audit and the QA comment follow.

Usage: tempo_base.py sync --repo R --branch B [--remote NAME] [--offline] [--timeout SEC]
       tempo_base.py moved --task DIR --repo R --from OLD_HEAD --to NEW_HEAD --base NEW_BASE [--old-base SHA]
                           [--resolved PATH ...] [--cfg CMD]
       tempo_base.py carry --task DIR --repo R --from OLD_HEAD --to HEAD --cfg CMD
`moved` prints one `BOTH: <path>` line per file, with `  DOC` at its end when no build, lint or test reads it, or
`BOTH: NIL`. --resolved: a file whose conflict was resolved by hand is always listed. So are the files of an earlier move
that no passed integrate or QA covers yet.
`carry` prints `CARRY: OK <report> holds at <head>` (twice changes nothing), or `CARRY: NO | <why>` and exits 3: QA has to
run. It refuses when QA did not pass, or code changed between the head QA saw and OLD_HEAD, or after the move.
`sync` prints:
  BASE: OK <branch> <sha> (up to date | no remote | offline, ...)
  BASE: UPDATED <branch> <old>..<new> (<n> commits, ...)
  BASE: STOP <branch> <reason>
  CHECKOUT: BASE <path>                      the repo checkout is the base head
  CHECKOUT: OTHER <path> <branch|detached> <sha>   it is not: read the base elsewhere
  HEAD: <full sha>                           the base commit to record (not on STOP)
Exit 0 OK or UPDATED, 2 STOP, 3 CARRY: NO, 1 usage or unexpected git error.
"""
import sys
from pathlib import Path

if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())

import argparse  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")


def git(repo, *args, timeout=60, check=True):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {(p.stderr or p.stdout).strip()}")
    return p


def rev(repo, ref):
    p = git(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False)
    return p.stdout.strip() if p.returncode == 0 else None


def count(repo, a, b):
    return int(git(repo, "rev-list", "--count", f"{a}..{b}").stdout.strip() or 0)


def worktrees(repo):
    """[(path, branch ref or None, head sha)] for every worktree of the repo."""
    out, cur = [], {}
    for line in git(repo, "worktree", "list", "--porcelain").stdout.splitlines() + [""]:
        if not line:
            if cur:
                out.append((cur.get("worktree"), cur.get("branch"), cur.get("HEAD")))
            cur = {}
            continue
        k, _, v = line.partition(" ")
        cur[k] = v
    return out


def pick_remote(repo, branch, wanted):
    if wanted:
        return wanted
    p = git(repo, "config", "--get", f"branch.{branch}.remote", check=False)
    if p.returncode == 0 and p.stdout.strip() and p.stdout.strip() != ".":
        return p.stdout.strip()
    remotes = git(repo, "remote").stdout.split()
    if "origin" in remotes:
        return "origin"
    return remotes[0] if len(remotes) == 1 else None


def stop(branch, reason):
    print(f"BASE: STOP {branch} {reason}")
    return 2


def checkout_line(repo, head):
    top = git(repo, "rev-parse", "--show-toplevel").stdout.strip()
    sha = git(repo, "rev-parse", "HEAD", check=False).stdout.strip()
    name = git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.strip() or "detached"
    if sha == head:
        print(f"CHECKOUT: BASE {top}")
    else:
        print(f"CHECKOUT: OTHER {top} {name} {sha[:10]}")


def sync(a):
    repo, branch = a.repo, a.branch
    if git(repo, "rev-parse", "--git-dir", check=False).returncode != 0:
        print(f"not a git repository: {repo}", file=sys.stderr)
        return 1
    remote = pick_remote(repo, branch, a.remote)
    local = rev(repo, f"refs/heads/{branch}")
    if remote is None:
        if local is None:
            return stop(branch, "no such local branch and no remote to fetch it from")
        print(f"BASE: OK {branch} {local[:10]} (no remote; local branch used as it is)")
        checkout_line(repo, local)
        print(f"HEAD: {local}")
        return 0
    rref = f"refs/remotes/{remote}/{branch}"
    if a.offline:
        known = rev(repo, rref)
        base = local or known
        if base is None:
            return stop(branch, f"--offline and neither {branch} nor {remote}/{branch} exists locally")
        note = "offline, not fetched"
        if local and known and local != known:
            note += f"; {count(repo, local, known)} behind and {count(repo, known, local)} ahead of the last-fetched {remote}/{branch}"
        print(f"BASE: OK {branch} {base[:10]} ({note})")
        checkout_line(repo, base)
        print(f"HEAD: {base}")
        return 0
    try:
        p = git(repo, "fetch", "--quiet", remote, f"+refs/heads/{branch}:{rref}", timeout=a.timeout, check=False)
    except subprocess.TimeoutExpired:
        return stop(branch, f"git fetch {remote} {branch} timed out after {a.timeout}s; check the network, "
                            f"or rerun with --offline to plan on the local {branch} as it is")
    if p.returncode != 0:
        err = " ".join((p.stderr or p.stdout).split())[:300]
        return stop(branch, f"git fetch {remote} {branch} failed: {err}")
    theirs = rev(repo, rref)
    if theirs is None:
        return stop(branch, f"{remote}/{branch} not found after fetch")
    if local is None:
        git(repo, "branch", "--quiet", "--track", branch, f"{remote}/{branch}")
        print(f"BASE: UPDATED {branch} NIL..{theirs[:10]} (created from {remote}/{branch})")
        checkout_line(repo, theirs)
        print(f"HEAD: {theirs}")
        return 0
    if local == theirs:
        print(f"BASE: OK {branch} {local[:10]} (up to date with {remote}/{branch})")
        checkout_line(repo, local)
        print(f"HEAD: {local}")
        return 0
    ahead, behind = count(repo, theirs, local), count(repo, local, theirs)
    if ahead and behind:
        return stop(branch, f"diverged from {remote}/{branch}: {ahead} local commits not on the remote, "
                            f"{behind} remote commits not local. Push or drop the local commits, then run again")
    if ahead:
        return stop(branch, f"{ahead} commits ahead of {remote}/{branch} (not pushed). A PR against "
                            f"{remote}/{branch} would carry them. Push or drop them, then run again")
    holders = [w for w in worktrees(repo) if w[1] == f"refs/heads/{branch}"]
    if holders:
        path = holders[0][0]
        p = git(path, "merge", "--ff-only", "--quiet", rref, check=False, timeout=a.timeout)
        if p.returncode != 0:
            err = " ".join((p.stderr or p.stdout).split())[:300]
            return stop(branch, f"{behind} behind {remote}/{branch}, and the checkout at {path} cannot "
                                f"fast-forward: {err}. Commit or stash there, then run again")
        how = f"fast-forwarded the checkout at {path}"
    else:
        git(repo, "update-ref", f"refs/heads/{branch}", theirs, local)
        how = "branch ref moved; not checked out"
    print(f"BASE: UPDATED {branch} {local[:10]}..{theirs[:10]} ({behind} commits, {how})")
    checkout_line(repo, theirs)
    print(f"HEAD: {theirs}")
    return 0


# ---------- a task branch on a newer base ----------

MOVES = "base-moves.jsonl"


def ancestor(repo, a, b):
    return git(repo, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def names(repo, a, b):
    out = git(repo, "diff", "--name-only", "--no-renames", "-z", a, b).stdout
    return [p for p in out.split("\0") if p]


def fork(repo, recorded, head, base):
    """Where the task's own commits start on head: its recorded base, unless head meets the new base later. The
    recorded one matters in a stack: when the branch below was rewritten, the two meet before the task's first commit."""
    meet = git(repo, "merge-base", head, base, check=False).stdout.strip()
    old = rev(repo, recorded) if recorded else None
    if old and ancestor(repo, old, head) and not (meet and ancestor(repo, old, meet)):
        return old
    if not meet:
        raise RuntimeError(f"{head} and {base} share no commit")
    return meet


def shared(repo, old, head, base):
    """The files both sides changed since `old`, a rename as both its names. Git may have merged them without a word.
    One the base renamed is listed under its new name too: that is where git put the task's edit."""
    theirs, mine = set(names(repo, old, base)), names(repo, old, head)
    parts = git(repo, "diff", "--name-status", "-M", "--diff-filter=R", "-z", old, base).stdout.split("\0")
    renamed = dict(zip(parts[1::3], parts[2::3]))  # status, old name, new name
    return list(dict.fromkeys(q for p in mine if p in theirs for q in (p, renamed.get(p)) if q))


def both_lines(paths, config):
    import tempo_affected as ta  # inside functions: `sync` needs none of it
    return [f"BOTH: {p}{'  DOC' if ta.no_code(config, [p]) else ''}" for p in paths] or ["BOTH: NIL"]


def record(task, old, new, both, resolved=()):
    with open(Path(task) / MOVES, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"from": old, "to": new, "both": both, "resolved": list(resolved)}) + "\n")


def moves(task):
    """The recorded moves of the task branch, oldest first, one recorded twice as one; a line that cannot be read is left out."""
    try:
        lines = (Path(task) / MOVES).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = {}
    for line in lines:
        try:
            m = json.loads(line)
            new = {"both": [str(p) for p in m["both"]], "resolved": [str(p) for p in m.get("resolved") or []]}
            held = out.setdefault((str(m["from"]), str(m["to"])), {"both": [], "resolved": []})
            for k, paths in new.items():
                held[k] += [p for p in paths if p not in held[k]]
        except (ValueError, KeyError, TypeError):
            continue
    return [{"from": old, "to": new, **held} for (old, new), held in out.items()]


def pending(repo, task, head):
    """The recorded moves that led to head and whose retest is not done, oldest first: a session may have died after a
    move. Done means that the last QA PASS covers it, or, before any PASS, a passed integration.md."""
    import tempo_audit  # inside functions: `sync` needs none of it
    import tempo_evidence
    import tempo_integrate
    read = lambda p: p.read_text(encoding="utf-8", errors="replace") if p and p.exists() else ""
    task, done = Path(task), []
    qa = read(tempo_audit.newest(task, r"qa-r(\d+)\.md"))
    seen = tempo_audit.qa_head(qa) if re.match(r"[-*\s]*PASS\b", tempo_audit.section(qa, 6)) else None
    if seen:
        done = [c for c, _ in tempo_evidence.trail(repo, task / "stamp-moves.txt", seen)]
    elif (last := tempo_integrate.last_report(read(task / "integration.md"))) and last.passed:
        done = [last.head]
    out = []
    for m in reversed(moves(task)):
        if not ancestor(repo, m["to"], head):
            continue
        if any(ancestor(repo, m["to"], c) for c in done):
            break
        out.insert(0, m)
        head = m["from"]
    return out


def with_pending(both, left):
    return list(dict.fromkeys([*both, *(p for m in left for p in m["both"])]))


def commit(repo, ref):
    found = rev(repo, ref)
    if not found:
        raise RuntimeError(f"{ref} is not a commit in {repo}")
    return found


def config_of(cfg, repo):
    import tempo_os
    r = subprocess.run([*tempo_os.split(cfg), "resolve", "--format", "json", "--repo", repo], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise RuntimeError(f"config resolve: {(r.stderr.strip() or 'failed').splitlines()[-1]}")
    return json.loads(r.stdout)["config"]


def moved(a):
    old, new, base = (commit(a.repo, r) for r in (a.old, a.new, a.base))
    if not ancestor(a.repo, base, new):
        raise RuntimeError(f"{a.new} does not hold the base {a.base}")
    both = shared(a.repo, fork(a.repo, a.old_base, old, base), old, base)
    both += [p for p in a.resolved if p not in both]
    if old != new and not any((m["from"], m["to"]) == (old, new) and set(both) <= set(m["both"]) and set(a.resolved) <= set(m["resolved"]) for m in moves(a.task)):
        record(a.task, old, new, both, a.resolved)
    both = with_pending(both, pending(a.repo, a.task, new))
    print("\n".join(both_lines(both, config_of(a.cfg, a.repo) if a.cfg else {})))
    return 0


def carry(a):
    import tempo_affected as ta
    import tempo_audit
    import tempo_evidence

    def no(why):
        print(f"CARRY: NO | {why}")
        return 3

    task, old, new = Path(a.task), commit(a.repo, a.old), commit(a.repo, a.new)
    qa = tempo_audit.newest(task, r"qa-r(\d+)\.md")
    text = qa.read_text(encoding="utf-8") if qa else ""
    if not re.match(r"[-*\s]*PASS\b", tempo_audit.section(text, 6)):
        return no(f"{qa.name} is no PASS" if qa else "no qa-rN.md")
    seen = tempo_audit.qa_head(text)
    if not seen or not rev(a.repo, seen):
        return no(f"{qa.name} names no head this repo knows")
    config, file = config_of(a.cfg, a.repo), task / "stamp-moves.txt"
    docs = lambda x, y: ta.no_code(config, paths) if (paths := names(a.repo, x, y)) else True
    at, tree = tempo_evidence.trail(a.repo, file, seen)[-1]
    if tree != tempo_evidence.git_tree(a.repo, new):
        step = next((m["to"] for m in reversed(moves(task)) if m["from"] == old and rev(a.repo, m["to"])), None)
        if not step:
            return no(f"no recorded move starts at {old[:12]}: run `moved` first")
        if not docs(at, old):
            return no(f"code changed between {at[:12]}, the last head {qa.name} covers, and {old[:12]}")
        if not docs(step, new):
            return no(f"code changed after the move, between {step[:12]} and {new[:12]}")
        lines = [] if tree == tempo_evidence.git_tree(a.repo, old) else [f"{at} {old}"]
        with open(file, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join([*lines, f"{old} {new}"]) + "\n")
    print(f"CARRY: OK {qa.name} holds at {new}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--repo", required=True)
    s.add_argument("--branch", required=True)
    s.add_argument("--remote")
    s.add_argument("--offline", action="store_true")
    s.add_argument("--timeout", type=int, default=90)
    for name, run in (("moved", moved), ("carry", carry)):
        s = sub.add_parser(name)
        for flag, dest in (("--task", "task"), ("--repo", "repo"), ("--from", "old"), ("--to", "new")):
            s.add_argument(flag, dest=dest, required=True)
        s.add_argument("--cfg", required=name == "carry")
        s.set_defaults(run=run)
        if name == "moved":
            s.add_argument("--base", required=True)
            s.add_argument("--old-base")
            s.add_argument("--resolved", nargs="+", action="extend", default=[])
    a = ap.parse_args()
    try:
        return getattr(a, "run", sync)(a)
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
