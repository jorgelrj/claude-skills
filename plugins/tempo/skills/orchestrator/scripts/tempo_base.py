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

Three commands serve a task that builds on work not merged yet (orchestrator 1.0.9). They read the pull requests with gh
and the branches from the remote, and never touch a local branch: another task may be at work on it.
`pick` finds where the task starts. What it needs -> what it starts on:
  nothing, or everything has merged           the base branch
  one open PR                                 that PR's branch
  several open PRs in one stack               the highest one it needs, also when a lower one has merged since
  several separate open PRs                   the first of them, with the others merged in (the base branch, with all of
                                              them merged in, when it also needs work that only the base branch holds)
A CHANGELOG.md that conflicts there keeps both sides' lines. The task's own work begins at the `HEAD:` commit: its tests,
review and QA read only what comes after it.
`below` says whether the work below moved since: a new commit, a merge, a PR that got another base.
`link` puts the task's PR and the open ones below it into one GitHub stack (tempo_stack.py), so that their checks run. A
PR that stays out is an ordinary chained PR.

Usage: tempo_base.py sync --repo R --branch B [--remote NAME] [--offline] [--timeout SEC]
       tempo_base.py moved --task DIR --repo R --from OLD_HEAD --to NEW_HEAD --base NEW_BASE [--old-base SHA]
                           [--resolved PATH ...] [--cfg CMD]
       tempo_base.py carry --task DIR --repo R --from OLD_HEAD --to HEAD --cfg CMD
       tempo_base.py pick --repo R --needs BRANCH[,BRANCH...] --cfg CMD [--offline] [--timeout SEC]
       tempo_base.py below --task DIR --repo R --cfg CMD [--force] [--timeout SEC]
       tempo_base.py link --task DIR --repo R --cfg CMD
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
`pick` prints BASE:, CHECKOUT: and HEAD: as `sync` does, and
  MERGED: <branch> <PR url|-> is in <branch>          nothing to build on: its work is there already
  MERGED-IN: <branch> <sha> <PR url|->                a separate PR whose work the start commit holds too
  INIT: <options>                                     for `tempo_state.py init`, as they are
`below` prints one of
  BELOW: NONE                                         the task builds on no unmerged work
  BELOW: SAME                                         nothing below moved
  BELOW: MOVED <branch> <what happened>               one per branch, then MERGED: and MERGED-IN: lines as above and
  ONTO: <commit>  PR-BASE: <branch>                   rebase onto it (tempo_integrate.py --kind REBASE --onto <commit>)
  SET: <options>                                      then, for `tempo_state.py set`, as they are
  BELOW: REBASED <task branch> to <commit> by GitHub  after the BELOW: MOVED lines, in place of ONTO: once a lower PR of a
                                                      GitHub stack merged, GitHub rebased the task's own PR too. Its change
                                                      is the same: put the task branch on that commit, then SET:
  BELOW: CLOSED <branch> <PR url>                     closed without a merge: the task keeps the commits it holds of it.
                                                      With MOVED lines too when another one moved
  BELOW: UNKNOWN <why>                                no answer from the remote or gh: ask again later
--force: give ONTO: although nothing below moved (the PR conflicts with the base branch).
Both print, when the separate PRs conflict with each other,
  BASE: AGENT <branch> conflicts in <paths>  WORKTREE: <path>      exit 3
Resolve and commit there, then run the same command again: it goes on from that commit.
`link` prints `LINK: OK stack <n>  PRS: <#n> ...` or `LINK: NO | <why>`, bottom to top; exit 0 for both.
Exit 0 OK or UPDATED, 2 STOP, 3 CARRY: NO or BASE: AGENT, 1 usage or unexpected git error.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())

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


# ---------- a task on work that is not merged yet ----------

MAX_CHAIN = 100  # GitHub's longest stack


class Unknown(Exception):
    """The remote or gh gave no answer."""


class Refuse(Exception):
    """The task cannot start on what it needs."""


class Clash(Exception):
    """Separate PRs that conflict with each other: an agent resolves them in the worktree."""


def is_changelog(path):
    return Path(path).name == "CHANGELOG.md"


def union_resolve(wt, path):
    """Keep both sides' lines of a conflicted file. False when a side deleted it (or git cannot)."""
    blobs = []
    for stage in (2, 1, 3):  # ours, base, theirs
        r = git(wt, "show", f":{stage}:{path}", check=False)
        if r.returncode != 0 and stage != 1:
            return False
        blobs.append(r.stdout if r.returncode == 0 else "")
    tmp = [Path(wt) / f"{path}.tempo-{i}" for i in range(3)]
    try:
        for f, text in zip(tmp, blobs):
            f.write_text(text, encoding="utf-8")
        r = git(wt, "merge-file", "-p", "--union", *map(str, tmp), check=False)
        if r.returncode < 0 or r.returncode >= 127:
            return False
        (Path(wt) / path).write_text(r.stdout, encoding="utf-8")
    finally:
        for f in tmp:
            f.unlink(missing_ok=True)
    return git(wt, "add", "--", path, check=False).returncode == 0


def unmerged(wt):
    return [p for p in git(str(wt), "diff", "--name-only", "--diff-filter=U", "-z").stdout.split("\0") if p]


class Below:
    """The PRs and remote branches under a task, each asked for once."""

    def __init__(self, repo, config, offline=False, timeout=90):
        self.repo, self.offline, self.timeout, self.prs, self.tips = repo, offline, timeout, {}, {}
        settings = config.get("git") or {}
        self.final = settings.get("base_branch") or "main"
        self.pr_base = (config.get("pr") or {}).get("base") or self.final
        self.finals = list(dict.fromkeys([self.final, self.pr_base]))
        self.root = Path(repo, settings.get("worktree_root") or ".tempo/worktrees")
        self.remote = pick_remote(repo, self.final, None)
        if not self.remote:
            raise Refuse("the repo has no remote, so no branch is waiting to be merged")

    def tip(self, branch):
        """The branch's head on the remote, fetched; None when the remote has no such branch."""
        if branch not in self.tips:
            ref = f"refs/remotes/{self.remote}/{branch}"
            if not self.offline:
                try:
                    r = git(self.repo, "ls-remote", self.remote, f"refs/heads/{branch}", timeout=self.timeout, check=False)
                    if r.returncode == 0 and r.stdout.strip():
                        sha = r.stdout.split()[0]
                        if rev(self.repo, ref) != sha:
                            r = git(self.repo, "fetch", "--quiet", self.remote, f"+refs/heads/{branch}:{ref}", timeout=self.timeout, check=False)
                            if r.returncode and rev(self.repo, ref) == sha:  # another session fetched it at the same moment
                                r.returncode = 0
                    elif r.returncode == 0:
                        self.tips[branch] = None
                        return None
                except subprocess.TimeoutExpired:
                    raise Unknown(f"git gave no answer from {self.remote} within {self.timeout} s")
                if r.returncode != 0:
                    raise Unknown(f"git could not read {branch} from {self.remote}: {' '.join((r.stderr or r.stdout).split())[:300]}")
            self.tips[branch] = rev(self.repo, ref)
        return self.tips[branch]

    def pr(self, branch):
        """The PR whose head is this branch of the repo: the open one, else the newest. {} for none, None when nobody can
        say (--offline, or no gh here)."""
        if branch not in self.prs:
            self.prs[branch] = self.ask(branch)
        return self.prs[branch]

    def ask(self, branch):
        import tempo_os
        if self.offline or not tempo_os.which("gh"):
            return None
        fields = "number,url,state,baseRefName,headRefOid,mergeCommit,isCrossRepository"
        try:
            r = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "all", "--limit", "50", "--json", fields], cwd=self.repo,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=self.timeout, stdin=subprocess.DEVNULL)
            found = json.loads(r.stdout or "[]") if r.returncode == 0 else None
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            raise Unknown(f"gh gave no answer about {branch}: {e}")
        if found is None:
            raise Unknown(f"gh gave no answer about {branch}: {' '.join((r.stderr or r.stdout).split())[:300]}")
        found = [p for p in found if not p.get("isCrossRepository")]  # a fork's branch of the same name is another one
        return next((p for p in found if p["state"] == "OPEN"), max(found, key=lambda p: p["number"], default={}))

    def under(self, branch):
        """The branches below this one: its open PR's base, that one's, and so on down to a branch with no open PR."""
        out = []
        while len(out) < MAX_CHAIN:
            pr = self.pr(branch) or {}
            branch = pr.get("baseRefName") if pr.get("state") == "OPEN" else None
            if not branch or branch in self.finals or branch in out:
                break
            out.append(branch)
        return out

    def settle(self, needs, current=None, kept=None):
        """(the branch to start on, [(branch, head, url)] of the open work the start holds, [(branch, url, where)] of what
        merged, [(branch, url)] of what was closed). current: the base branch the task stands on already, with separate work
        merged in; it stays there. kept: {branch: head} of what the task holds: that head stays when the PR was closed."""
        states, todo, merged, live, closed = {}, list(needs), [], {}, []
        while todo:  # every PR is asked about before any branch is fetched: what gh calls merged is then in what git gives
            b = todo.pop(0)
            if b in states or b in self.finals:
                continue
            pr = states[b] = self.pr(b)
            if (pr or {}).get("state") == "MERGED":
                into = pr.get("baseRefName") or self.final
                merged.append((b, pr.get("url") or "-", into))
                todo.append(into)  # merged into another PR's branch: that one holds the work now
        final = self.tip(self.final)
        if not final:
            raise Refuse(f"{self.remote} has no branch {self.final}")
        there = []  # (what merged into a final branch, its merge commit, its last head)
        for b, url, into in merged:
            if into in self.finals:
                made = (states[b].get("mergeCommit") or {}).get("oid")
                if made and not (self.tip(into) and ancestor(self.repo, made, self.tip(into))):
                    raise Unknown(f"{url} was merged, but {into} on {self.remote} does not hold its merge commit {made[:10]}")
                there.append(((b, url, into), made, states[b].get("headRefOid")))
        for b, pr in states.items():
            state, url = (pr or {}).get("state"), (pr or {}).get("url") or "-"
            if state == "MERGED":
                continue
            if state == "CLOSED":
                closed.append((b, url))
                if (kept or {}).get(b):
                    live[b] = (kept[b], url)
                continue
            tip = self.tip(b)
            if not tip:
                raise Refuse(f"{self.remote} has no branch {b}" + ("" if pr is None else ", and no PR was opened from it"))
            into = None if url.startswith("http") else next((f for f in self.finals if self.tip(f) and ancestor(self.repo, tip, self.tip(f))), None)
            if into:
                merged.append((b, "-", into))
                there.append((merged[-1], tip, tip))
                continue
            live[b] = (tip, url)
        covered = {x for b in live for x in self.under(b)}
        tops = sorted((b for b in live if b not in covered), key=lambda b: b in dict(closed))  # an open one is the better base
        for b in list(tops):  # one whose head another holds, the later of two with the same head
            if any(o != b and ancestor(self.repo, live[b][0], live[o][0]) and (live[o][0] != live[b][0] or tops.index(o) < tops.index(b)) for o in tops):
                tops.remove(b)
        holds = [(b, *live[b]) for b in tops]
        lost = [m for m in there if not any(self.carries(h, *m) for h in holds)]
        if not (lost or current or not holds):
            return tops[0], holds, merged, closed
        # the final branch that holds all that merged, the one the task stands on first
        fits = (f for f in dict.fromkeys([current or self.final, *self.finals]) if self.tip(f) and all(
            into == f or (made and ancestor(self.repo, made, self.tip(f))) for (_, _, into), made, _ in lost))
        onto = next(fits, None)
        if not onto or (current and onto != current):
            raise Refuse("no one branch holds all it needs: " + ", ".join(f"{b} merged into {into}" for (b, _, into), _, _ in lost))
        return onto, holds, merged, closed

    def carries(self, hold, merged, made, last):
        """Whether an open branch holds the work of a merged PR, or was cut from it: then it is the next one up in that line,
        and takes the rest of it when it moves."""
        branch, tip, _ = hold
        if last and not self.offline and not rev(self.repo, last):  # its branch may be gone; the commit is still served
            with contextlib.suppress(subprocess.TimeoutExpired):
                git(self.repo, "fetch", "--quiet", self.remote, last, timeout=self.timeout, check=False)
        if any(c and rev(self.repo, c) and ancestor(self.repo, c, tip) for c in (made, last)):
            return True
        if (self.pr(branch) or {}).get("baseRefName") == merged[0]:
            return True
        meet = git(self.repo, "merge-base", last, tip, check=False).stdout.strip() if last and rev(self.repo, last) else ""
        if not (meet and made and rev(self.repo, f"{made}^")) or ancestor(self.repo, meet, self.tip(merged[2])):
            return False
        # both may only stand on one lower PR that merged before: then what they share was in the base ahead of this merge, and
        # the open branch lacks the merged work. A conflict, or a git older than 2.38, says no: the start then takes both.
        r = git(self.repo, "merge-tree", "--write-tree", f"{made}^", meet, check=False)
        return r.returncode == 0 and r.stdout.split()[:1] != [git(self.repo, "rev-parse", f"{made}^^{{tree}}").stdout.strip()]

    def start(self, onto, holds, owner=""):
        """The commit the task's own work begins at. The separate PRs are merged in a worktree of this process alone; the same
        heads always give the same commit, so a session that died before it wrote the commit down loses nothing. Only a
        worktree with a conflict is kept for the next call: a file in the git folder names it. owner: whose start it is, so
        that two tasks on the same PRs never resolve in one worktree."""
        tip = next((h[1] for h in holds if h[0] == onto), None) or self.tip(onto)
        extra = [h for h in holds if h[0] != onto]
        if not extra:
            return tip
        tag = hashlib.sha1(" ".join([owner, tip, *(h[1] for h in extra)]).encode()).hexdigest()[:12]
        common = git(self.repo, "rev-parse", "--git-common-dir").stdout.strip()
        note = Path(self.repo, common) / f"tempo-start-{tag}"
        wt = Path(note.read_text(encoding="utf-8").strip()) if note.exists() else None
        if wt and (wt / ".git").exists():
            open_paths = unmerged(wt)
            if open_paths or rev(str(wt), "MERGE_HEAD") or git(str(wt), "status", "--porcelain", "--untracked-files=no").stdout.strip():
                branch = next((h[0] for h in extra if not ancestor(str(wt), h[1], "HEAD")), extra[-1][0])
                raise self.clash(branch, open_paths or ["a merge that is not committed yet"], wt)
        else:
            self.sweep(tag, tip)
            wt = (self.root / f"start-{tag}-{os.getpid()}").resolve()
            git(self.repo, "worktree", "add", "--quiet", "--detach", str(wt), tip, timeout=600)
        kept = False
        try:
            for branch, head, url in extra:
                self.merge(wt, branch, head, url)
            return rev(str(wt), "HEAD")
        except Clash:
            tmp = note.with_name(f"{note.name}.{os.getpid()}")
            tmp.write_text(str(wt), encoding="utf-8")
            os.replace(tmp, note)
            kept = True
            raise
        finally:
            # one an agent worked in goes only once its result is a commit that the next lines hand out
            if not kept and (sys.exc_info()[0] is None or not note.exists()):
                git(self.repo, "worktree", "remove", "--force", str(wt), check=False, timeout=600)
                note.unlink(missing_ok=True)

    def sweep(self, tag, tip):
        """Remove what a killed call left: a worktree of a dead process in which nothing was merged yet."""
        import tempo_os
        for old in self.root.glob(f"start-{tag}-*"):
            pid = old.name.rpartition("-")[2]
            if pid.isdigit() and not tempo_os.alive(int(pid)) and (old / ".git").exists() and rev(str(old), "HEAD") == tip \
                    and not rev(str(old), "MERGE_HEAD"):
                git(self.repo, "worktree", "remove", "--force", str(old), check=False, timeout=600)

    def clash(self, branch, paths, wt):
        return Clash(f"BASE: AGENT {branch} conflicts in {', '.join(paths)}  WORKTREE: {wt}")

    def merge(self, wt, branch, head, url):
        wt = str(wt)
        if ancestor(wt, head, "HEAD"):
            return
        when = max(int(git(wt, "show", "-s", "--format=%ct", c).stdout.split()[0]) for c in ("HEAD", head))
        env = {**os.environ, "GIT_AUTHOR_DATE": f"@{when} +0000", "GIT_COMMITTER_DATE": f"@{when} +0000", "GIT_EDITOR": "true"}
        run = lambda *args: subprocess.run(["git", "-C", wt, *args], capture_output=True, text=True, encoding="utf-8",  # noqa: E731
                                           errors="replace", env=env, stdin=subprocess.DEVNULL, timeout=600)
        r = run("merge", "--quiet", "--no-ff", "--no-verify", "-m", f"Merge branch '{branch}'" + (f" ({url})" if url != "-" else ""), head)
        if r.returncode == 0:
            return
        paths = unmerged(wt)
        if not paths:
            raise RuntimeError(f"cannot merge {branch}: {((r.stderr or r.stdout).strip() or 'failed').splitlines()[-1]}")
        bad = [p for p in paths if not (is_changelog(p) and union_resolve(wt, p))]
        if bad:
            raise self.clash(branch, bad, wt)
        r = run("commit", "--quiet", "--no-verify", "--no-edit")
        if r.returncode:
            raise RuntimeError(f"cannot commit the merge of {branch}: {((r.stderr or r.stdout).strip() or 'failed').splitlines()[-1]}")

    def options(self, onto, holds, head):
        """What the state records, for `init` and `set`."""
        words = ["--base-branch", onto, "--base-commit", head]
        words += ["--pr-base", onto if onto not in self.finals else ""]
        for branch, tip, url in holds:
            words += ["--below", f"{tip}:{branch}:{url}"]
        return shlex.join(words if holds else [*words, "--below", ""])

    def notes(self, onto, holds, merged):
        return [f"MERGED: {b} {url} is in {into}" for b, url, into in merged] + \
               [f"MERGED-IN: {b} {tip[:10]} {url}" for b, tip, url in holds if b != onto]


def pr_state(st):
    """OPEN, MERGED or CLOSED, as the task's record has its main PR; None without one."""
    main = next((e for e in st.get("prs") or [] if isinstance(e, dict) and e.get("main")), None)
    return (main or {}).get("state") or ("OPEN" if st.get("pr") else None)


def holds(repo, st, branch):
    """Whether the task's own pushed branch holds the last push of `branch`; None when git cannot say. Reads only what this
    checkout last saw of the remote."""
    mine = st.get("task_branch")
    if not mine or not branch:
        return None
    try:
        remote = pick_remote(str(repo), mine, None) or "origin"
        code = git(str(repo), "merge-base", "--is-ancestor", *(f"refs/remotes/{remote}/{b}" for b in (branch, mine)), check=False).returncode
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return None
    return {0: True, 1: False}.get(code)


def lacks(repo, st, among):
    """The branch of `among` below the task whose last push the task's own pushed branch does not hold, else None. For a PR in
    a GitHub stack: GitHub keeps calling one CLEAN that fell behind the one below it."""
    if not st.get("linked"):
        return None
    return next((x["branch"] for x in st.get("below") or [] if x["branch"] in among and holds(repo, st, x["branch"]) is False), None)


def out_of_line(tasks):
    """[(folder, state, the lower branch, the lower PR)] of each ended task whose stacked PR lacks the last push of the PR
    below it. tasks: [(folder, state)]. A lower PR that is still being changed is not judged yet."""
    ended = [(d, st) for d, st in tasks if st.get("status") == "DONE" and pr_state(st) == "OPEN"]
    urls, out = {st.get("pr") for _, st in ended}, []
    for d, st in ended:
        low = lacks(Path(d).parent.parent, st, {x["branch"] for x in st.get("below") or [] if x.get("url") in urls})
        if low:
            out.append((d, st, low, next(x["url"] for x in st["below"] if x["branch"] == low)))
    return out


def rebased(below, st, onto):
    """(the new head, the commit its own work begins at) when GitHub itself rebased the task's PR onto `onto`, as it does with
    the rest of a stack after the merge of a lower PR; None when the branch did not move, or holds other changes."""
    branch, repo = st.get("task_branch"), below.repo
    mine, tip = rev(repo, f"refs/heads/{branch}") if branch else None, below.tip(branch) if branch and st.get("pr") else None
    if not (mine and tip and st.get("base_commit")) or ancestor(repo, mine, tip) or ancestor(repo, tip, mine):
        return None
    base = git(repo, "merge-base", tip, below.tip(onto), check=False).stdout.strip()

    def patch(a, b):  # byte for byte, without the blob names and line numbers: `git patch-id` takes a change of indentation for none
        r = subprocess.run(["git", "-C", str(repo), "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--full-index",
                            "--binary", a, b], capture_output=True, timeout=60)
        if r.returncode:
            raise RuntimeError(f"git diff {a[:10]} {b[:10]}: {r.stderr.decode('utf-8', 'replace').strip()}")
        return [b"@@" if x.startswith(b"@@ ") else x for x in r.stdout.split(b"\n") if not x.startswith(b"index ")]
    return (tip, base) if base and base != tip and patch(st["base_commit"], mine) == patch(base, tip) else None


def pick(a):
    needs = [b for b in re.split(r"[,\s]+", a.needs) if b]
    try:
        if not needs:
            raise Refuse("--needs names no branch")
        below = Below(a.repo, config_of(a.cfg, a.repo), a.offline, a.timeout)
        onto, holds, merged, closed = below.settle(needs)
        if closed:
            return stop(closed[0][0], f"its PR {closed[0][1]} was closed without a merge")
        head = below.start(onto, holds, os.environ.get("TEMPO_FLEET", ""))
    except Clash as e:
        print(e)
        return 3
    except (Refuse, Unknown) as e:
        return stop(",".join(needs), str(e))
    why = "everything it needs has merged" if not holds else "with separate work merged in" if any(h[0] != onto for h in holds) else "not merged yet"
    print(f"BASE: OK {onto} {below.tip(onto)[:10]} ({why})")
    print("\n".join(below.notes(onto, holds, merged) or ["MERGED: NIL"]))
    checkout_line(a.repo, head)
    print(f"HEAD: {head}\nINIT: {below.options(onto, holds, head)}")
    return 0


def below_command(a):
    import tempo_state
    st = tempo_state.read(a.task) or {}
    had = st.get("below") or []
    if not had:
        print("BELOW: NONE")
        return 0
    try:
        below = Below(a.repo, config_of(a.cfg, a.repo), timeout=a.timeout)
        onto, holds, merged, closed = below.settle([x["branch"] for x in had], st["base_branch"] if st.get("base_branch") in below.finals else None,
                                                   {x["branch"]: x["head"] for x in had})
        now, moved, gone = {b: tip for b, tip, _ in holds}, [], [f"BELOW: CLOSED {b} {url}" for b, url in closed]
        for x in had:
            into = next((w for b, _, w in merged if b == x["branch"]), None)
            if into:
                moved.append(f"BELOW: MOVED {x['branch']} merged into {into}")
            elif x["branch"] in now and now[x["branch"]] != x["head"]:
                moved.append(f"BELOW: MOVED {x['branch']} {x['head'][:10]}..{now[x['branch']][:10]}")
        if not moved and not a.force:
            print("\n".join(gone or ["BELOW: SAME"]))
            return 0
        github = rebased(below, st, onto) if st.get("linked") and moved and len(holds) < 2 else None
        if github:
            print("\n".join([*gone, *moved, *below.notes(onto, holds, merged), f"BELOW: REBASED {st['task_branch']} to {github[0]} by GitHub",
                             f"SET: {below.options(onto, holds, github[1])}"]))
            return 0
        head = below.start(onto, holds, str(Path(a.task).resolve()))
    except Clash as e:
        print(e)
        return 3
    except (Refuse, Unknown) as e:
        print(f"BELOW: UNKNOWN {e}")
        return 0
    print("\n".join([*gone, *(moved or ([] if gone else ["BELOW: SAME"])), *below.notes(onto, holds, merged),
                     f"ONTO: {head}  PR-BASE: {below.pr_base if onto in below.finals else onto}",
                     f"SET: {below.options(onto, holds, head)}"]))
    return 0


def delivery(task, config):
    """`stack` or `per-node`: the choice of the campaign the task runs in, else the repo's."""
    import tempo_state
    task = Path(task).resolve()
    for rec in tempo_state.records("campaign", unreadable=[]).values():
        try:
            if any(n.get("task_dir") and Path(n["task_dir"]).resolve() == task for n in rec["nodes"].values()):
                return rec["plan"].get("delivery") or rec["settings"].get("delivery") or "per-node"
        except (KeyError, TypeError, AttributeError):
            continue
    return (config.get("campaign") or {}).get("delivery") or "stack"


def link(a):
    import tempo_state

    def keep(word):  # the campaign reads it: only a linked stack merges from its top
        with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit, tempo_state.StoreError):
            tempo_state.main(["set", str(a.task), "--linked", word])

    def no(why):
        if below:
            keep("off")
        print(f"LINK: NO | {why}")
        return 0

    st = tempo_state.read(a.task) or {}
    below, base = st.get("below") or [], st.get("base_branch")
    if not below:
        return no("it builds on no open PR")
    if not st.get("pr"):
        return no("the task has no PR yet")
    if len(below) > 1 or below[0]["branch"] != base:
        return no(f"it is built on separate PRs; merge {', '.join(x['url'] for x in below)} first")
    config = config_of(a.cfg, a.repo)
    if delivery(a.task, config) == "per-node":
        return no("campaign.delivery is per-node; merge the PRs below it first")
    mixed = {s.get("pr") for _, s in tempo_state.tasks() if len(s.get("below") or []) > 1
             or any(x["branch"] != s.get("base_branch") for x in s.get("below") or [])} - {None}
    chain = [st["pr"]]
    try:
        tree = Below(a.repo, config, timeout=a.timeout)
        for branch in [base, *tree.under(base)]:
            pr = tree.pr(branch) or {}
            if pr.get("state") != "OPEN":
                break
            chain.insert(0, pr["url"])
            if pr["url"] in mixed:
                return no(f"{pr['url']} below it is built on separate PRs")
    except (Refuse, Unknown) as e:
        return no(str(e))
    if len(chain) < 2:
        return no(f"no open PR has the branch {base}")
    try:
        r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "tempo_stack.py"), "link", "--prs", ",".join(chain),
                            "--repo", str(a.repo)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return no(str(e))
    lines = [x for x in r.stdout.splitlines() if x] or [(r.stderr.strip() or f"exit {r.returncode}").splitlines()[-1]]
    if r.returncode:
        return no(" ".join(lines))
    keep("on")
    print(f"LINK: OK {lines[-1].partition(': ')[2]}")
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
    for name, run in (("pick", pick), ("below", below_command), ("link", link)):
        s = sub.add_parser(name)
        s.add_argument("--repo", required=True)
        s.add_argument("--cfg", required=True)
        s.add_argument("--timeout", type=int, default=90)
        s.set_defaults(run=run)
        if name == "pick":
            s.add_argument("--needs", required=True)
            s.add_argument("--offline", action="store_true")
        else:
            s.add_argument("--task", required=True)
        if name == "below":
            s.add_argument("--force", action="store_true")
    a = ap.parse_args()
    try:
        return getattr(a, "run", sync)(a)
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
