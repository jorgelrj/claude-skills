#!/usr/bin/env python3
"""TEMPO branches: delete local work-order and repro branches once the task branch holds their work,
and the task branch itself once its PR merged; `finish` ends a task's worktrees and branches, remote ones too.

`git branch -d` only deletes a branch merged into HEAD or its upstream. TEMPO's
work-order branches are merged into the task branch, not into the base branch the
main checkout sits on, so `-d` always refuses. This script checks each branch
against the task branch itself and deletes it with `-D` only when nothing on it
would be lost.

A branch is deleted only when one of these holds:
  merged   its tip is an ancestor of the task branch (local, or its remote copy)
  patches  every commit it has that the task branch lacks has an equal patch there (git cherry)
  folded   its tip is an ancestor of an earlier tip of the task branch (reflog or --from)
           whose tree is the tree of a commit the task branch still has: FOLD squashed
           the fixups and kept the content. A later rebase (UPDATE, REBASE) changes every
           tree, so the trees of an earlier tip whose commits all have an equal patch in
           the task branch count too
A branch is always kept when it is the task or base branch, is checked out in a
worktree, has an upstream, or exists on a remote under the same name. prune,
sweep and shipped never touch a remote branch.

`shipped` deletes the task branch after its PR merged. A squash or rebase merge leaves
its commits outside the base branch, so no ancestry check can prove it; the PR can.
It deletes with `-D` only when the PR (read with `gh pr view`) is MERGED, its head
branch is this branch, the local tip equals the PR's headRefOid, every remote copy of
the branch is gone or at that same commit, and no worktree has it checked out.

`finish` is the end of a task: its own worktrees, local branches and remote branches, and nothing else. The task is
a task folder <checkout>/.tempo/<task-id> (anything else is refused) and the slices it lists in that .tempo/;
it works in that checkout, which must share --repo's git directory. It fetches first. A task of flow QA or INV
(/tempo:qa, /tempo:investigate) made no branch: its task_branch is the branch it read, printed as KEPT, and only
its worktrees are ended. Then:
  worktrees  one is the task's only when it sits directly in --worktree-root (git.worktree_root, default
             .tempo/worktrees, relative to that checkout) and its folder name is a task id, or a task id and `-`,
             for the task or a slice (the longest id in .tempo/ wins, so another task's `T-1-2-wo-01` is not
             `T-1`'s), and it holds one of the task's branches, or a detached HEAD in the base or in the task's
             branches: two checkouts can share an absolute root and a task id. Never the main checkout, never
             another task's. A worktree that fails any of this but holds a task branch or bears a task id is
             KEPT and named. One is removed only when it is not locked and `git status` lists nothing (ignored
             files, such as setup's links, do not count, but each is named on an IGNORED line, and those that no build
             made and the main checkout lacks, an edited .env say, are copied to worktree-files/<worktree>/ in the
             task folder first; more than 500 of them or 20 MB keep the worktree). With --cfg, the worktree's teardown lines (`<cfg> teardown --worktree`) run first;
             a failed one keeps the worktree. Then `git worktree remove` without --force, so git still refuses a
             file written after the check; its reason is printed. Git refuses every worktree with initialized
             submodules (setup fills them), so such a worktree is checked again after teardown, its submodules
             included, and removed with --force only when that check is clean and every commit its submodules
             hold (HEAD, local branches, stash) is on the submodule's remote or in the main checkout's copy of
             it: --force deletes the worktree's own submodule git dirs. Otherwise it is KEPT and those commits named. A task worktree whose folder is gone is removed
             by its path alone: never a repo-wide `git worktree prune`.
  work-order and repro branches (the state's and the patterns'): prune's rules against their task branch, or
             their content is in the base (below). A pushed one is kept.
  task branches, the slices' and the task's: kept when a worktree has one checked out, or it is the base or the
             remote's default branch. Otherwise deleted when its content is in the base:
               merged   the tip is an ancestor of <remote>/<base>
               landed   `git merge-tree --write-tree <remote>/<base> <tip>` gives the tree of <remote>/<base>:
                        merging it would change nothing (a squash merge brought it in). Needs git 2.38; on an
                        older git the branch is kept and the line says why
               in X     the tip is an ancestor of task branch X, whose tip is merged or landed (a slice inside
                        the parent that shipped as one squash)
               shipped  (the local branch only) one of its PRs MERGED into the task's base (baseRefName) with
                        this tip as head; the PR keeps the commits. It never counts for another branch, and never
                        for a remote delete: a merge that was reverted since is not in the base
                          A branch something still builds on is always kept, local and remote: the base of an open PR, of a task
             that has not ended, or of a campaign node or queued fleet worker that starts on it. The same holds for
             `shipped` and for a slice's branch in `prune`. When an open PR on it cannot be asked for, it is kept.
             A slice's task branch that was never pushed also goes when the parent task branch holds its work
             (prune's rules), so the slices go at SHIP while the PR is still open.
  remote task branches: `git push <remote> --force-with-lease=<branch>:<tip> --delete <branch>`, only when its
             PR (the state's, or `gh pr list --head <branch> --state all`) is MERGED or CLOSED, none is open, the
             remote tip is that PR's headRefOid (nothing pushed after), it is not the base or default branch, and
             the tip's content is in the base (merged, landed or in X; a PR merged into another branch does not
             count). The line names the PR: the branch can be restored from the PR page. A rejected lease keeps
             the branch and prints git's reason. Work-order and repro branches on a remote are never touched (`pushed`).
The push hook denies a raw remote delete in a TEMPO session; this script is the one path, because it checks first.

`fold` squashes a task branch's `fixup!` commits into the commits they fix, before the first push. It works in the
integration worktree only, and either ends with the same tree and every commit green, or leaves the branch where it was:
  refused   the branch is on the remote (or the remote cannot be read), or the worktree has uncommitted changes
  put back  the rebase conflicts, the tree changed, a `fixup!` subject is left, or a --check command fails on a commit
It prints `FOLD: DONE  HEAD: <sha>  FROM: <sha>  COMMITS: <n>` and the subjects, `FOLD: NONE` when there is no fixup, or
`FOLD: SKIPPED (<reason>)`; all three exit 0, and an ERROR exits 1. With --report it adds the DONE line to §4 of
integration.md. A run may take minutes (one --check per commit): call it through tempo_run.py.

Usage: tempo_branches.py <command> [args]
  fold   --worktree W --task-branch B --base SHA [--check CMD ...] [--remote origin] [--report integration.md]
  prune  --repo R --task-branch B [--base-branch X] [--branch NAME ...] [--glob PATTERN ...]
         [--from SHA ...] [--dry-run]
         check and delete the named branches and the ones matching the globs
         (default globs: tempo/N-wo-*, tempo/N-repro with N = B without its type word, the 0.14
         tempo/B-wo-*, tempo/B-repro, and the pre-0.14 B-wo-*, B-repro; --glob takes {branch}, {name})
  sweep  --repo R [--wo-pattern P ...] [--repro-pattern P ...] [--dry-run]
         prune for every task in R/.tempo/ whose stage is DONE, with its slices' task branches (a split
         task); patterns take {branch} and {name} (defaults: the globs above); then shipped for the task
         branch when the state has a pr. It ends before it deletes anything while a task's state cannot be read;
         a folder with a state that is another program's or a neighbour's does not end it
  shipped --repo R --branch B [--pr URL|NUMBER] [--dry-run]
         delete the task branch B when its PR (default: the PR gh finds for B) merged with B's tip
  pushed --repo R
         list remote branches under tempo/. Those names are TEMPO's local work branches and
         should never have been pushed; the script only reports them, it never touches a remote
  finish --repo R --task DIR [--wo-pattern P ...] [--repro-pattern P ...] [--remote origin] [--cfg CMD]
         [--worktree-root PATH] [--from SHA ...] [--worktrees-only] [--dry-run]
         the end of task DIR (.tempo/<task-id>) and its slices: worktrees, local and remote branches, as above;
         --cfg is the config script command (`<cfg>`), to run each worktree's teardown lines first; --from as prune;
         --worktrees-only leaves every branch alone (git.delete_merged_local_branches: false).
         tempo_land.py calls it from Python, with the final base branch (a stacked task's own base is the branch below)
         and the PR heads whose merge it found there: such a local branch counts as shipped
Prints one line per branch: DELETED <branch> <sha> (<why>), WOULD-DELETE (--dry-run) or
KEPT <branch> (<reason>); SKIPPED <task branch> when it does not exist; PUSHED <remote>/<branch>.
finish also prints REMOVED <worktree> (<branch>), WOULD-REMOVE or KEPT <worktree> (<reason>), and the remote's
lines as <remote>/<branch>. Before the REMOVED or WOULD-REMOVE line of a worktree that holds git-ignored files (a build
folder, an .env, a QA tool install, inside its submodules too; links left out), an IGNORED <worktree> (<n> git-ignored paths go with it: ...) line
names them: git deletes them with the worktree. A SAVED (or WOULD-SAVE) line after it names those that were copied, and where to.
Exit 0 ok, 1 error.
"""
import argparse
import filecmp
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_os  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")


GIT_MAX = None      # seconds one git call may take; the scheduled landing sets both
TEARDOWN_MAX = 600  # seconds one teardown line may take


def git(repo, *args, check=True):
    # stopped halfway, a removal leaves a worktree with files missing, which then looks like uncommitted work for ever
    limit = None if args[:2] == ("worktree", "remove") else GIT_MAX
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=limit)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"git {' '.join(args)}: no answer in {limit} s") from e
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r


def out(repo, *args):
    return git(repo, *args).stdout.strip()


def ok(repo, *args):
    return git(repo, *args, check=False).returncode == 0


def sha(repo, ref):
    r = git(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def local_branches(repo):
    return out(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()


def checked_out(repo):
    names = set()
    for line in out(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("branch refs/heads/"):
            names.add(line[len("branch refs/heads/"):])
    return names


def on_remote(repo, name):
    refs = out(repo, "for-each-ref", "--format=%(refname)", "refs/remotes").splitlines()
    return any(r.split("/", 3)[-1] == name for r in refs if r.count("/") >= 3)


def has_upstream(repo, name):
    return ok(repo, "rev-parse", "--verify", "--quiet", f"{name}@{{upstream}}")


def task_tips(repo, task):
    """The task branch's tips: local, each remote copy."""
    tips = [sha(repo, f"refs/heads/{task}")]
    for r in out(repo, "for-each-ref", "--format=%(refname)", "refs/remotes").splitlines():
        if r.count("/") >= 3 and r.split("/", 3)[-1] == task:
            tips.append(sha(repo, r))
    return [t for t in tips if t]


def task_trees(repo, tips):
    """Trees of the task branch's latest commits (capped; a fold rewrites only the task's own)."""
    return set(out(repo, "log", "--format=%T", "-n", "2000", *tips).splitlines())


def earlier_tips(repo, task, extra):
    r = git(repo, "reflog", "show", "--format=%H", f"refs/heads/{task}", check=False)
    seen, tips = set(), []
    for h in [*extra, *(r.stdout.split() if r.returncode == 0 else [])]:
        full = sha(repo, h)
        if full and full not in seen:
            seen.add(full)
            tips.append(full)
    return tips


def contained(repo, tip, task, tips, extra):
    for t in tips:
        if ok(repo, "merge-base", "--is-ancestor", tip, t):
            return "merged"
    for t in tips:
        lines = out(repo, "cherry", t, tip).splitlines()
        if lines and all(l.startswith("-") for l in lines):
            return "patches"
    earlier = earlier_tips(repo, task, extra)
    # a rebase after the fold: the rebased-away tip's patches are all in the task branch
    rebased = [e for e in earlier if any(all(l.startswith("-") for l in out(repo, "cherry", t, e).splitlines()) for t in tips)]
    trees = task_trees(repo, tips + rebased)
    for r in earlier:
        if ok(repo, "merge-base", "--is-ancestor", tip, r) and out(repo, "rev-parse", r + "^{tree}") in trees:
            return "folded"
    return None


def unshipped(repo, tip, tips):
    return out(repo, "rev-list", "--count", tip, *[f"^{t}" for t in tips])


def prune(repo, task, base, names, globs, extra, dry):
    tips = task_tips(repo, task)
    if not tips:
        print(f"SKIPPED {task} (task branch not found; nothing checked)")
        return
    have = local_branches(repo)
    cands = []
    for n in names:
        if n not in cands:
            cands.append(n)
    for g in globs:
        for n in have:
            if fnmatch.fnmatchcase(n, g) and n not in cands:
                cands.append(n)
    busy = checked_out(repo)
    for n in cands:
        tip = sha(repo, f"refs/heads/{n}")
        if tip is None:
            continue
        if n in (task, base):
            print(f"KEPT {n} (task or base branch)")
        elif n in busy:
            print(f"KEPT {n} (checked out in a worktree)")
        elif has_upstream(repo, n) or on_remote(repo, n):
            print(f"KEPT {n} (pushed or tracking a remote branch)")
        else:
            why = contained(repo, tip, task, tips, extra)
            needed = builds_on(repo, n) if why and n in names and not n.startswith(LOCAL_PREFIX) else None
            if not why:
                print(f"KEPT {n} ({unshipped(repo, tip, tips)} commits not in {task})")
            elif needed:
                print(f"KEPT {n} ({needed})")
            elif dry:
                print(f"WOULD-DELETE {n} {tip[:10]} ({why})")
            elif sha(repo, f"refs/heads/{n}") != tip:
                print(f"KEPT {n} (moved while checking)")
            else:
                git(repo, "branch", "-D", n)
                print(f"DELETED {n} {tip[:10]} ({why})")


def pr_view(repo, pr):
    try:
        r = subprocess.run(["gh", "pr", "view", pr, "--json", "state,headRefOid,headRefName"], cwd=repo,
                           capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    if r.returncode != 0:
        return None, r.stderr.strip().splitlines()[-1] if r.stderr.strip() else f"exit {r.returncode}"
    return json.loads(r.stdout), None


def shipped(repo, branch, pr, dry):
    tip = sha(repo, f"refs/heads/{branch}")
    if tip is None:
        print(f"SKIPPED {branch} (branch not found)")
        return
    if branch in checked_out(repo):
        print(f"KEPT {branch} (checked out in a worktree)")
        return
    data, err = pr_view(repo, pr or branch)
    if err:
        print(f"KEPT {branch} (gh pr view failed: {err})")
        return
    head = data.get("headRefOid") or ""
    if data.get("state") != "MERGED":
        print(f"KEPT {branch} (PR {str(data.get('state')).lower()}, not merged)")
    elif data.get("headRefName") != branch:
        print(f"KEPT {branch} (the PR's head branch is {data.get('headRefName')})")
    elif tip != head:
        n = out(repo, "rev-list", "--count", tip, f"^{head}") if sha(repo, head) else "unknown"
        print(f"KEPT {branch} (local tip {tip[:10]} is not the PR head {head[:10]}; {n} commits not in the PR)")
    elif any(sha(repo, r) != head for r in out(repo, "for-each-ref", "--format=%(refname)", "refs/remotes").splitlines()
             if r.count("/") >= 3 and r.split("/", 3)[-1] == branch):
        print(f"KEPT {branch} (a remote copy is not at the PR head)")
    elif (needed := builds_on(repo, branch)):
        print(f"KEPT {branch} ({needed})")
    elif dry:
        print(f"WOULD-DELETE {branch} {tip[:10]} (shipped)")
    elif sha(repo, f"refs/heads/{branch}") != tip:
        print(f"KEPT {branch} (moved while checking)")
    else:
        git(repo, "branch", "-D", branch)
        print(f"DELETED {branch} {tip[:10]} (shipped)")


# tempo/{name} since 0.15.0 ({name}: the task branch without its type word), tempo/{branch} in 0.14.0,
# <task>-wo-NN before that.
WO_PATTERNS = ["tempo/{name}-wo-*", "tempo/{branch}-wo-*", "{branch}-wo-*"]
REPRO_PATTERNS = ["tempo/{name}-repro", "tempo/{branch}-repro", "{branch}-repro"]


def fill(pattern, task):
    name = task.split("/", 1)[1] if "/" in task else task
    return pattern.replace("{branch}", task).replace("{name}", name)
LOCAL_PREFIX = "tempo/"
NOT_OWNER_FLOWS = ("QA", "INV")  # flows that never make a branch: their task_branch is someone else's


def slice_branches(root, s):
    """Task branches of a split task's slices: child folders in this repo's .tempo/ (a workspace child lives elsewhere)."""
    tempo, names = (root / ".tempo").resolve(), []
    for c in (s.get("children") or {}).values():
        f = Path(c.get("folder") or "").resolve()
        b = (tempo_state.read(f) or {}).get("task_branch") if f.parent == tempo else None
        if b:
            names.append(b)
    return names


MERGE_TREE_MIN = (2, 38)  # git merge-tree --write-tree


def git_version(repo):
    m = re.search(r"(\d+)\.(\d+)", out(repo, "version"))
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def short(ref):
    return ref.split("/", 2)[-1] if ref.startswith("refs/") else ref


def base_ref(repo, remote, base):
    """<remote>/<base> after the fetch; the local base when the remote has no such branch."""
    for r in (f"refs/remotes/{remote}/{base}", f"refs/heads/{base}"):
        if base and sha(repo, r):
            return r
    return None


def in_base(repo, tip, ref, merge_tree):
    """(why, None) when tip's content is in ref, else (None, reason). merged: tip is an ancestor of ref. landed:
    merging tip into ref would change nothing, so a squash merge (of this branch or a later one) brought it in."""
    if ref is None:
        return None, "no base branch to check against"
    if ok(repo, "merge-base", "--is-ancestor", tip, ref):
        return "merged", None
    n = out(repo, "rev-list", "--count", tip, f"^{ref}")
    if not merge_tree:
        return None, f"{n} commits not in {short(ref)}; git is older than 2.38, so the landed check cannot run"
    r = git(repo, "merge-tree", "--write-tree", ref, tip, check=False)
    words = r.stdout.split()
    if r.returncode == 0 and words and words[0] == out(repo, "rev-parse", ref + "^{tree}"):
        return "landed", None
    return None, f"{n} commits not in {short(ref)}, and their content is not there"


def worktrees(repo):
    """Linked worktrees, the main checkout left out: dicts with path, head, branch, locked, prunable."""
    wts = []
    for line in out(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            wts.append({"path": line[9:], "head": None, "branch": None, "locked": False, "prunable": False})
        elif not wts:
            continue
        elif line.startswith("HEAD "):
            wts[-1]["head"] = line[5:]
        elif line.startswith("branch refs/heads/"):
            wts[-1]["branch"] = line[len("branch refs/heads/"):]
        elif line.split(" ", 1)[0] in ("locked", "prunable"):
            wts[-1][line.split(" ", 1)[0]] = True
    return wts[1:]


def owner(name, ids):
    """The task id a worktree folder is named for: the longest id it equals or starts with followed by `-`."""
    best = None
    for i in ids:
        if (name == i or name.startswith(i + "-")) and (best is None or len(i) > len(best)):
            best = i
    return best


def load_state(folder):
    return tempo_state.read(folder)


def task_set(root, d):
    """[(task id, state)]: task folder d, then the slices it lists in the same .tempo/. A workspace child lives in
    its own repo and runs finish there."""
    tempo = (root / ".tempo").resolve()
    s = load_state(d)
    if s is None:
        raise RuntimeError(f"no readable task state in {d}")
    tasks = [(Path(d).resolve().name, s)]
    for c in (s.get("children") or {}).values():
        if not c.get("folder"):
            continue
        f = Path(c["folder"])
        f = (f if f.is_absolute() else root / f).resolve()
        cs = load_state(f) if f.parent == tempo else None
        if cs:
            tasks.append((f.name, cs))
    return tasks


def run_teardown(repo, cfg, path):
    """Run the lines `<cfg> teardown --worktree <path>` prints. None when all pass, else the reason."""
    if not cfg:
        return None
    try:
        r = subprocess.run([*(cfg if isinstance(cfg, list) else tempo_os.split(cfg)), "teardown", "--repo", str(repo), "--worktree", path], cwd=repo,
                           capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"teardown lines not read: {e}"
    if r.returncode != 0:
        return f"teardown lines not read: {(r.stderr.strip().splitlines() or ['exit %d' % r.returncode])[-1]}"
    for line in r.stdout.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            t = subprocess.run(tempo_os.shell(line), cwd=repo, capture_output=True, text=True, timeout=TEARDOWN_MAX,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"teardown failed: {e}"
        if t.returncode != 0:
            return f"teardown failed: exit {t.returncode} from {line[:80]}"
    return None


IGNORED_SHOWN = 8
# git-ignored folders that tools make again
BUILT = re.compile(r"(?:node_modules|bower_components|build|dist|out|target|obj|vendor|tmp|temp|logs|coverage|htmlcov|_build|"
                   r"dist-newstyle|test-results|playwright-report|Pods|DerivedData|__pycache__|venv|\.venv|\.tox|\.nox|\.eggs|"
                   r"\.gradle|\.kotlin|\.cxx|\.build|\.swiftpm|\.dart_tool|\.next|\.nuxt|\.svelte-kit|\.angular|\.turbo|\.expo|"
                   r"\.terraform|\.nyc_output|\.stack-work|\.playwright-mcp|\.?[\w-]*cache|cmake-build-.*|.*\.egg-info)")
SAVED = "worktree-files"  # in the task folder
SAVE_FILES, SAVE_BYTES = 500, 20_000_000


def submodule_paths(path):
    """The absolute paths of worktree `path`'s initialized submodules, nested ones included. Empty when it has none or
    git cannot list them."""
    r = git(path, "submodule", "foreach", "--recursive", "--quiet", "pwd", check=False)
    return [line for line in r.stdout.splitlines() if line] if r.returncode == 0 else []


def ignored_files(path):
    """The git-ignored paths in worktree `path` that `git worktree remove` deletes with it, those inside its
    submodules included (as `<submodule>/<path>`): whole ignored folders as one `dir/` entry. Links are left out
    (setup's links: the files stay where they point), and so is anything git cannot list."""
    found = []
    for d in [path, *submodule_paths(path)]:
        r = git(d, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z", check=False)
        if r.returncode != 0:
            continue
        pre = Path(os.path.relpath(d, path)).as_posix() + "/" if d != path else ""
        found += [pre + rel for rel in r.stdout.split("\0") if rel and not Path(d, rel.rstrip("/")).is_symlink()]
    return found


def to_save(repo, path, ignored):
    """The files among a worktree's `ignored` paths that may be a person's own, as relative paths: not in a build folder,
    not a link, and not the same as the main checkout's file (setup copied it)."""
    found = []
    for rel in ignored:
        if any(BUILT.fullmatch(x) for x in Path(rel).parts[:None if rel.endswith("/") else -1]):
            continue
        files = [Path(rel)]
        if rel.endswith("/"):
            files = []
            for top, dirs, names in os.walk(Path(path, rel)):
                if "pyvenv.cfg" in names or "CACHEDIR.TAG" in names:  # a virtual environment, a cache
                    dirs[:] = []
                    continue
                dirs[:] = [x for x in dirs if not BUILT.fullmatch(x)]
                files += [Path(os.path.relpath(Path(top, x), path)) for x in names]
        for f in files:
            here, main = Path(path, f), Path(repo, f)
            if not os.path.lexists(here):  # a name this system reads in another way: never remove it unsaved
                raise OSError(f"{f} is not found")
            if here.is_symlink() or not here.is_file() or f.suffix == ".pyc" or f.name == ".DS_Store":
                continue
            if not (main.is_file() and filecmp.cmp(here, main, shallow=False)):
                found.append(f)
    return found


def save_ignored(repo, path, ignored, folder, dry):
    """Copy the git-ignored files of worktree `path` that may be a person's own to `folder`/<worktree>. None, or why the
    worktree has to stay."""
    try:
        files = to_save(repo, path, ignored)
        if not files:
            return None
        names = ", ".join(f.as_posix() for f in files[:IGNORED_SHOWN]) + (
            f", and {len(files) - IGNORED_SHOWN} more" if len(files) > IGNORED_SHOWN else "")
        if len(files) > SAVE_FILES or sum(Path(path, f).stat().st_size for f in files) > SAVE_BYTES:
            return f"{len(files)} git-ignored files that no build made are too many to copy: {names}"
        to = Path(folder, Path(path).name)
        if not dry:
            to.mkdir(parents=True, exist_ok=True)
            Path(folder, ".gitignore").write_text("*\n", encoding="utf-8")  # an .env never gets committed
            for f in files:
                Path(to, f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(Path(path, f), Path(to, f))
        print(f"{'WOULD-SAVE' if dry else 'SAVED'} {path} ({names} -> {to})")
    except OSError as e:
        return f"its git-ignored files could not be copied: {e}"
    return None


def submodule_git_dirs(modules):
    """Every submodule git dir under `modules` (a worktree's <git-dir>/modules), nested ones included, as
    (name, dir, readable): a dir with HEAD and objects/ is one (its own modules/ is walked for nested ones); a name may
    hold slashes, so other dirs are walked into. A dir that holds a HEAD file but no objects/ is not readable."""
    found = []

    def walk(d, name):
        try:
            kids = sorted(c for c in d.iterdir() if c.is_dir() and not c.is_symlink())
        except OSError:
            found.append((name or ".", d, False))
            return
        if (d / "HEAD").is_file():
            found.append((name, d, (d / "objects").is_dir()))
            if (d / "modules").is_dir():
                walk_names(d / "modules", name + "/")
            return
        for c in kids:
            walk(c, f"{name}/{c.name}")

    def walk_names(d, pre):
        try:
            kids = sorted(c for c in d.iterdir() if c.is_dir() and not c.is_symlink())
        except OSError:
            found.append((pre.rstrip("/") or ".", d, False))
            return
        for c in kids:
            walk(c, pre + c.name)

    walk_names(modules, "")
    return found


def unsaved_submodule_commits(repo, path):
    """The commits in worktree `path`'s submodules that would exist nowhere once the worktree is removed with --force:
    a linked worktree keeps its submodules' git dirs under its own git dir (<git-dir>/modules/<name>), and --force
    deletes them. Every git dir found there counts, a deinitialized submodule's and one `git submodule foreach` cannot
    list included. A submodule's HEAD, each of its local branches and its stash are safe only when one of the
    submodule's remote-tracking refs contains them (they are on its remote), or a ref in the main checkout's store of
    that submodule (<common-dir>/modules/<name>) does. Returns `<name> <sha> (<ref>)` lines; a submodule git dir git
    cannot read, or a worktree whose git dir git cannot name, counts as unsaved."""
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False).stdout.strip()
    r = git(path, "rev-parse", "--absolute-git-dir", check=False)
    own = r.stdout.strip() if r.returncode == 0 else ""
    if not own:
        return [f"{path} (git cannot name its git dir)"]
    modules = Path(own, "modules")
    if not modules.is_dir():
        return []
    lost = []
    for name, gd, readable in submodule_git_dirs(modules):

        def sub(*args):
            return subprocess.run(["git", f"--git-dir={gd}", *args], capture_output=True, text=True)

        refs = sub("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/stash") if readable else None
        if refs is None or refs.returncode != 0:
            lost.append(f"{name} (git cannot read it)")
            continue
        cand = Path(common, "modules", gd.relative_to(modules)) if common else None
        store = cand if cand is not None and cand.is_dir() else None
        head = sub("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        tips = {}  # commit -> the refs that hold it, HEAD first
        pairs = [(head.stdout.strip() if head.returncode == 0 else None, "HEAD")]
        pairs += [tuple(x.split(" ", 1)) for x in refs.stdout.splitlines() if x]
        for tip, ref in pairs:
            if tip:
                tips.setdefault(tip, []).append(short(ref))
        for tip, names in tips.items():
            if sub("for-each-ref", "--count=1", "--contains", tip, "refs/remotes").stdout.strip():
                continue
            if store and subprocess.run(
                    ["git", f"--git-dir={store}", "for-each-ref", "--count=1", "--contains", tip,
                     "refs/heads", "refs/remotes", "refs/tags"], capture_output=True, text=True).stdout.strip():
                continue
            lost.append(f"{name} {tip[:10]} ({', '.join(names)})")
    return lost


def worktree_status(path):
    """`git status --porcelain` of worktree `path`, every untracked file and every submodule change listed (a
    submodule's own config may set ignore=all). Ignored files are not listed."""
    return git(path, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none", check=False)


def has_submodules(path):
    """True when worktree `path` has initialized submodules: their git dirs sit in the worktree's own git dir under
    modules/, and git then refuses `git worktree remove` without --force."""
    r = git(path, "rev-parse", "--absolute-git-dir", check=False)
    return r.returncode == 0 and Path(r.stdout.strip(), "modules").is_dir()


def finish_worktrees(repo, ids, others, branches, tips, wroot, base, merge_tree, cfg, dry, saved):
    """Remove the task's own clean worktrees: directly under wroot (git.worktree_root) and named for one of ids.
    Returns the branches they held. `saved`: where their git-ignored files that no build made go. A worktree anywhere else that holds one of the task's branches is kept."""
    freed = set()
    for w in worktrees(repo):
        p = Path(w["path"])
        own = owner(p.name, ids | others) if p.resolve().parent == wroot else None
        if own not in ids:
            if w["branch"] in branches:
                print(f"KEPT {p} (holds {w['branch']}, but is not one of the task's worktrees under {wroot})")
            continue  # another task's worktree, or not TEMPO's: never touched
        path = str(p)
        what = w["branch"] or f"detached {str(w['head'])[:10]}"
        # the name alone is not proof: two checkouts can share an absolute worktree root and a task id
        if w["branch"] and w["branch"] not in branches:
            print(f"KEPT {path} (named for {own}, but holds {w['branch']}, not one of the task's branches)")
            continue
        if not w["branch"] and not (w["head"] and (
                in_base(repo, w["head"], base, merge_tree)[0]
                or any(ok(repo, "merge-base", "--is-ancestor", w["head"], t) for t in tips))):
            print(f"KEPT {path} (named for {own}, but {what} is neither in the base nor in the task's branches)")
            continue
        if w["locked"]:
            print(f"KEPT {path} (locked)")
            continue
        if w["prunable"] or not p.is_dir():
            # forget this one worktree only; `git worktree prune` would forget every missing one in the repo
            if dry:
                print(f"WOULD-REMOVE {path} ({what}; folder already gone)")
            else:
                r = git(repo, "worktree", "remove", path, check=False)
                if r.returncode != 0:
                    print(f"KEPT {path} (folder gone, but git still lists it: {' '.join(r.stderr.split())[:200]})")
                    continue
                print(f"REMOVED {path} ({what}; folder already gone)")
            freed.add(w["branch"])
            continue
        st = worktree_status(path)  # ignored files not listed
        if st.returncode != 0:
            print(f"KEPT {path} (git status failed: {st.stderr.strip()[:120]})")
            continue
        if st.stdout.strip():
            print(f"KEPT {path} ({len(st.stdout.splitlines())} uncommitted or untracked paths)")
            continue
        if has_submodules(path):
            # --force (below) deletes the worktree's own submodule git dirs: a commit made there and never pushed
            # would then exist nowhere, even when the task branch that points at it is kept
            unsaved = unsaved_submodule_commits(repo, path)
            if unsaved:
                print(f"KEPT {path} ({len(unsaved)} submodule commits are on no remote and not in the main "
                      f"checkout: {', '.join(unsaved[:IGNORED_SHOWN])})")
                continue
        lost = ignored_files(path)
        if lost:
            more = f", and {len(lost) - IGNORED_SHOWN} more" if len(lost) > IGNORED_SHOWN else ""
            print(f"IGNORED {path} ({len(lost)} git-ignored paths go with it: {', '.join(lost[:IGNORED_SHOWN])}{more})")
            why = save_ignored(repo, path, lost, saved, dry)
            if why:
                print(f"KEPT {path} ({why})")
                continue
        if dry:
            print(f"WOULD-REMOVE {path} ({what})")
            freed.add(w["branch"])
            continue
        why = run_teardown(repo, cfg, path)
        if why:
            print(f"KEPT {path} ({why})")
            continue
        if has_submodules(path):
            # git refuses any worktree whose submodules were initialized, clean or not, and only --force gets past
            # that, which also skips git's own clean check. So check again here, after teardown, submodules included.
            st = worktree_status(path)
            unsaved = unsaved_submodule_commits(repo, path) if st.returncode == 0 and not st.stdout.strip() else []
            if unsaved:
                print(f"KEPT {path} (after teardown, {len(unsaved)} submodule commits are on no remote and not in "
                      f"the main checkout: {', '.join(unsaved[:IGNORED_SHOWN])})")
                continue
            if st.returncode != 0 or st.stdout.strip():
                print(f"KEPT {path} (has submodules, and after teardown "
                      + (f"git status failed: {st.stderr.strip()[:120]})" if st.returncode != 0 else
                         f"{len(st.stdout.splitlines())} uncommitted or untracked paths)"))
                continue
            r = git(repo, "worktree", "remove", "--force", path, check=False)
            if r.returncode != 0:
                print(f"KEPT {path} (git worktree remove refused: {' '.join(r.stderr.split())[:200]})")
                continue
            print(f"REMOVED {path} ({what}; with its submodules, clean after teardown)")
            freed.add(w["branch"])
            continue
        # no --force: git removes a worktree whose only extra files are ignored (setup's links), and refuses one
        # that gained a modified or untracked file after the check above (during teardown, say)
        r = git(repo, "worktree", "remove", path, check=False)
        if r.returncode != 0:
            print(f"KEPT {path} (git worktree remove refused: {' '.join(r.stderr.split())[:200]})")
            continue
        print(f"REMOVED {path} ({what})")
        freed.add(w["branch"])
    freed.discard(None)
    return freed


def gh_prs(repo, branch, pr):
    """(every PR whose head is `branch`, the state's own PR included, None), or (None, error)."""
    fields = "url,state,headRefOid,headRefName,baseRefName"
    calls = [["pr", "list", "--head", branch, "--state", "all", "--json", fields]]
    if pr:
        calls.insert(0, ["pr", "view", str(pr), "--json", fields])
    found = []
    for args in calls:
        try:
            r = subprocess.run(["gh", *args], cwd=repo, capture_output=True, text=True, timeout=120,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, str(e)
        if r.returncode != 0:
            return None, (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1]
        try:
            data = json.loads(r.stdout or "[]")
        except ValueError:
            return None, "gh printed no JSON"
        for p in data if isinstance(data, list) else [data]:
            if p.get("headRefName") == branch and p.get("url") not in [f.get("url") for f in found]:
                found.append(p)
    return found, None


def remote_tip(repo, remote, branch):
    """(sha, None); ("", None) when the remote has no such branch; (None, error) when it cannot be read."""
    r = git(repo, "ls-remote", "--heads", remote, f"refs/heads/{branch}", check=False)
    if r.returncode != 0:
        return None, (r.stderr.strip().splitlines() or ["ls-remote failed"])[-1]
    for line in r.stdout.splitlines():
        h, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}":
            return h, None
    return "", None


def remote_default(repo, remote):
    r = git(repo, "ls-remote", "--symref", remote, "HEAD", check=False)
    m = re.search(r"^ref: refs/heads/(\S+)\tHEAD", r.stdout, re.M)
    return m.group(1) if m else None


class Content:
    """Whether a task branch tip's content is in the base: in_base (merged, landed), or an ancestor of another task
    branch tip that is itself merged or landed (a slice inside the parent that shipped as one squash). For the local
    branch only, `shipped` also counts: a PR of that branch MERGED into the base at that tip (the PR keeps it)."""

    def __init__(self, repo, remote, base, base_name, merge_tree, task_branches, prs, landed=()):
        self.landed = set(landed)  # (branch, head) of the PRs whose merge the caller found in the base
        self.repo, self.base, self.base_name, self.merge_tree, self.prs = repo, base, base_name, merge_tree, prs
        self.settled = []  # (branch, tip) whose content is in the base; never by `shipped` alone
        for b in task_branches:
            for t in {sha(repo, f"refs/heads/{b}"), sha(repo, f"refs/remotes/{remote}/{b}")} - {None}:
                if in_base(repo, t, base, merge_tree)[0]:
                    self.settled.append((b, t))

    def why(self, branch, tip, shipped=False):
        why, reason = in_base(self.repo, tip, self.base, self.merge_tree)
        if why is None:
            for b, t in self.settled:
                if b != branch and ok(self.repo, "merge-base", "--is-ancestor", tip, t):
                    return f"in {b}, which is in {short(self.base or '')}", None
        if why is None and shipped and ((branch, tip) in self.landed or any(
                p.get("state") == "MERGED" and p.get("headRefOid") == tip and p.get("baseRefName") == self.base_name
                for p in self.prs.get(branch, (None,))[0] or [])):
            why = "shipped"
        return why, reason


def builds_on(repo, branch, own=()):
    """What still builds on `branch`: a task that has not ended, a campaign node or a queued fleet worker, or an open
    PR; None when nothing does. `own`: task folders that do not count, the ones being finished. What cannot be read
    counts, since the branch may be needed."""
    own = {Path(d).resolve() for d in own}
    try:
        states = tempo_state.tasks()
        for folder, s in states:
            if folder.resolve() not in own and s.get("status") not in ("DONE", "DROPPED") and s.get("stage") != "DONE" \
                    and branch in (s.get("base_branch"), s.get("pr_base"), *(x.get("branch") for x in s.get("below") or [])):
                return f"task {folder.name} builds on it"
        makers = {folder.resolve() for folder, s in states if s.get("task_branch") == branch}
        if makers:
            who = waits_for(makers)
            if who:
                return f"{who} builds on it"
    except tempo_state.StoreError as e:
        return f"could not read what builds on it: {e}"
    if not ok(repo, "remote", "get-url", "origin"):
        return None
    try:
        r = subprocess.run(["gh", "pr", "list", "--base", branch, "--state", "open", "--json", "url"], cwd=repo,
                           capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        found = json.loads(r.stdout or "[]") if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        found = None
    if found is None:
        return "could not ask which open PR builds on it"
    return f"PR {found[0].get('url')} is open and builds on it" if found else None


def waits_for(makers):
    """The campaign node or fleet worker with no task yet that will start on the branch of one of the task folders."""
    def made(rec):
        return bool(rec and rec.get("task_dir") and Path(rec["task_dir"]).resolve() in makers)

    for c in tempo_state.records("campaign").values():
        if c.get("state") in ("DONE", "PARTIAL", "STOPPED"):
            continue
        nodes = c.get("nodes") or {}
        for e in c["plan"].get("edges") or []:
            to = nodes.get(e.get("to")) or {}
            if e.get("kind") in ("code", "stack") and made(nodes.get(e.get("from"))) and not to.get("task_dir") \
                    and to.get("status") not in ("DONE", "SKIPPED"):
                return f"campaign node {e['to']}"
    workers = tempo_state.records("fleet")
    for key, w in workers.items():
        if not w.get("task_dir") and any(made(workers.get(k)) for k in w.get("stacks_on") or [w.get("stack_on")]) \
                and w.get("status") not in ("DONE", "FAILED", "ABORTED", "DROPPED"):
            return f"fleet worker {key}"
    return None


def finish_task_branch(repo, branch, keep, busy, content, dry, parent=None, extra=(), blocked=lambda b: None):
    """parent: the task branch a slice's task branch went into (9.6); an unpushed slice branch it holds goes too."""
    tip = sha(repo, f"refs/heads/{branch}")
    if tip is None:
        return
    if branch in keep:
        print(f"KEPT {branch} (base or default branch)")
        return
    if branch in busy:
        print(f"KEPT {branch} (checked out in a worktree)")
        return
    why, reason = content.why(branch, tip, shipped=True)
    if why is None and parent and not (has_upstream(repo, branch) or on_remote(repo, branch)):
        ptips = task_tips(repo, parent)
        why = (contained(repo, tip, parent, ptips, list(extra)) if ptips else None) and f"in {parent}"
    needed = blocked(branch) if why else None
    if why is None:
        print(f"KEPT {branch} ({reason})")
    elif needed:
        print(f"KEPT {branch} ({needed})")
    elif dry:
        print(f"WOULD-DELETE {branch} {tip[:10]} ({why})")
    elif sha(repo, f"refs/heads/{branch}") != tip:
        print(f"KEPT {branch} (moved while checking)")
    else:
        git(repo, "branch", "-D", branch)
        print(f"DELETED {branch} {tip[:10]} ({why})")


def finish_remote(repo, remote, branch, keep, prs, err, content, dry, blocked=lambda b: None):
    label = f"{remote}/{branch}"
    tip, terr = remote_tip(repo, remote, branch)
    if terr:
        print(f"KEPT {label} (could not read the remote: {terr})")
        return
    if not tip:
        return  # not on the remote
    if branch in keep:
        print(f"KEPT {label} (base or default branch)")
        return
    if err:
        print(f"KEPT {label} (gh failed: {err})")
        return
    open_pr = next((p for p in prs if p.get("state") == "OPEN"), None)
    if open_pr:
        print(f"KEPT {label} (PR {open_pr.get('url')} is open)")
        return
    done = [p for p in prs if p.get("state") in ("MERGED", "CLOSED")]
    if not done:
        print(f"KEPT {label} (no merged or closed PR has it as head)")
        return
    pr = next((p for p in done if p.get("headRefOid") == tip), None)
    if pr is None:
        print(f"KEPT {label} (remote tip {tip[:10]} is not the head of PR {done[0].get('url')}: pushed after it)")
        return
    state = str(pr.get("state")).lower()
    if sha(repo, tip) is None:
        print(f"KEPT {label} (remote tip {tip[:10]} not fetched, so its content cannot be checked)")
        return
    # merged or closed, the content must be in the base: a PR merged into another branch, or reverted, is not
    why, reason = content.why(branch, tip)
    if why is None:
        print(f"KEPT {label} (PR {pr.get('url')} {state} into {pr.get('baseRefName') or '?'}; {reason})")
        return
    needed = blocked(branch)
    if needed:
        print(f"KEPT {label} ({needed})")
        return
    note = f"PR {pr.get('url')} {state}, {why}; restore it from the PR page"
    if dry:
        print(f"WOULD-DELETE {label} {tip[:10]} ({note})")
        return
    # the lease fails the delete when someone pushed after the check
    r = git(repo, "push", f"--force-with-lease=refs/heads/{branch}:{tip}", remote, "--delete", branch, check=False)
    if r.returncode != 0:
        lines = [l.strip() for l in r.stderr.splitlines() if l.strip()]
        why = next((l for l in lines if "[rejected]" in l or "stale info" in l), lines[-1] if lines else "?")
        print(f"KEPT {label} (push --delete failed: {why})")
    else:
        print(f"DELETED {label} {tip[:10]} ({note})")


def task_root(repo, task_dir):
    """The checkout that holds task_dir as <checkout>/.tempo/<task-id>; it must share repo's git directory."""
    d = Path(task_dir).resolve()
    linked = d.parent.name != ".tempo" or not (d.parent.parent / ".git").exists()
    if linked:  # a `.tempo` that is a link belongs to the checkout it is named in
        d = Path(task_dir).absolute()
    root = d.parent.parent.resolve()
    if d.parent.name != ".tempo" or d.resolve().parent != (root / ".tempo").resolve() or not tempo_state.is_task(d):
        raise RuntimeError(f"{task_dir} is not a task folder <checkout>/.tempo/<task-id> with a task")
    if linked:  # two checkouts can link to one folder: the task's branches are those of its own
        own = tempo_state._locate(d)[1]["path"]
        if not os.path.samefile(own, root):
            raise RuntimeError(f"{task_dir} is a task of {own}: name it by its path there")
    top = git(root, "rev-parse", "--show-toplevel", check=False)
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root:
        raise RuntimeError(f"{root} is not the top of a git checkout, so {task_dir} is not under <checkout>/.tempo")

    def common(r):
        return Path(out(r, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    if common(root) != common(repo):
        raise RuntimeError(f"{task_dir} belongs to another repository than {repo}")
    return root


def finish(repo, task_dir, patterns, remote, cfg, dry, worktrees_only=False, extra=(), worktree_root=None, final=None,
           landed=()):
    """final: the branch the work ended in, where that is not the task's own base. landed: (branch, head) of its PRs whose
    merge is in it."""
    root = task_root(repo, task_dir)
    repo = root  # .tempo, the worktree root and the teardown lines are this checkout's
    wroot = Path(worktree_root or ".tempo/worktrees").expanduser()
    wroot = (wroot if wroot.is_absolute() else root / wroot).resolve()
    tasks = task_set(root, Path(task_dir))
    ids = {i for i, _ in tasks}
    unread = []
    others = {p.name for p, _ in tempo_state.tasks(root, unreadable=unread) + unread}
    # another checkout's .tempo can link to the same folder: every folder in it but a worktree may be a task, whoever's
    # it is
    others = (others | {p.name for p in (root / ".tempo").resolve().iterdir() if not (p / ".git").exists()}) - ids
    base_name = final or tasks[0][1].get("base_branch")
    has_remote = ok(repo, "remote", "get-url", remote)
    if has_remote:
        f = git(repo, "fetch", "--prune", remote, check=False)
        if f.returncode != 0:
            print(f"WARN fetch {remote} failed ({(f.stderr.strip().splitlines() or ['?'])[-1]}); checking against the last fetch")
    base = base_ref(repo, remote, base_name)
    merge_tree = git_version(repo) >= MERGE_TREE_MIN
    keep = {base_name, remote_default(repo, remote) if has_remote else None} - {None}
    # a /tempo:qa or /tempo:investigate task records a branch it looked at, never one it made: the PR author's head
    # (a fork's name can even match an unrelated branch on the remote). Its tips still let a detached worktree go.
    seen = list(dict.fromkeys(s["task_branch"] for _, s in tasks if s.get("task_branch")))
    owned = [(i, s) for i, s in tasks if s.get("flow") not in NOT_OWNER_FLOWS]
    task_branches = list(dict.fromkeys(s["task_branch"] for _, s in owned if s.get("task_branch")))
    have = local_branches(repo)
    work = {}  # task branch -> its work-order and repro branches
    for _, s in owned:
        t = s.get("task_branch")
        if not t:
            continue
        names = [w.get("branch") for w in (s.get("work_orders") or {}).values() if isinstance(w, dict) and w.get("branch")]
        globs = list(dict.fromkeys(fill(g, t) for g in patterns))
        names += [n for n in have if any(fnmatch.fnmatchcase(n, g) for g in globs)]
        work[t] = [n for n in dict.fromkeys(names) if n not in task_branches]
    branches = set(task_branches) | {n for ns in work.values() for n in ns}
    print(f"# {' '.join(i for i, _ in tasks)}")
    for i, s in tasks:
        if s.get("flow") in NOT_OWNER_FLOWS and s.get("task_branch") and s["task_branch"] not in task_branches:
            print(f"KEPT {s['task_branch']} (flow {s['flow']} of {i}: a branch it looked at, not one TEMPO made)")
    tips = [t for b in seen for t in task_tips(repo, b)]
    freed = finish_worktrees(repo, ids, others, branches, tips, wroot, base, merge_tree, cfg, dry,
                             Path(task_dir) / SAVED)
    if worktrees_only:
        return
    busy = checked_out(repo) - (freed if dry else set())
    # work-order and repro branches: in their task branch (merged, patches, folded) or in the base (merged, landed)
    for t, names in work.items():
        tips = task_tips(repo, t)
        for n in names:
            tip = sha(repo, f"refs/heads/{n}")
            if tip is None:
                continue
            if n in busy:
                print(f"KEPT {n} (checked out in a worktree)")
                continue
            if has_upstream(repo, n) or on_remote(repo, n):
                print(f"KEPT {n} (pushed or tracking a remote branch)")
                continue
            why = contained(repo, tip, t, tips, list(extra)) if tips else None
            if why is None:
                why, reason = in_base(repo, tip, base, merge_tree)
                if tips and why is None:
                    reason = f"{unshipped(repo, tip, tips)} commits not in {t}; {reason}"
            if why is None:
                print(f"KEPT {n} ({reason})")
            elif dry:
                print(f"WOULD-DELETE {n} {tip[:10]} ({why})")
            elif sha(repo, f"refs/heads/{n}") != tip:
                print(f"KEPT {n} (moved while checking)")
            else:
                git(repo, "branch", "-D", n)
                print(f"DELETED {n} {tip[:10]} ({why})")
    prs = {}
    for _, s in owned:
        b = s.get("task_branch")
        if b and b not in prs:
            pr = s.get("pr") if isinstance(s.get("pr"), (str, int)) else None
            prs[b] = gh_prs(repo, b, pr) if has_remote else ([], None)
    content = Content(repo, remote, base, base_name, merge_tree, task_branches, prs, landed)
    needed = {}
    blocked = lambda b: needed[b] if b in needed else needed.setdefault(
        b, builds_on(repo, b, [root / ".tempo" / i for i in ids]))
    parent = tasks[0][1].get("task_branch") if tasks[0][1].get("flow") not in NOT_OWNER_FLOWS else None
    # task branches, slices first and the parent last: the local branch, then its copy on the remote
    for b in reversed(task_branches):
        found, err = prs[b]
        finish_task_branch(repo, b, keep, busy, content, dry, None if b == parent else parent, extra, blocked)
        if has_remote:
            finish_remote(repo, remote, b, keep, found or [], err, content, dry, blocked)


def leftovers(wt, branch):
    """End what a killed run left half done in the worktree, and put it on the branch."""
    for name in ("rebase-merge", "rebase-apply"):
        if Path(wt, out(wt, "rev-parse", "--git-path", name)).exists():
            git(wt, "rebase", "--abort")
            break
    if sha(wt, "MERGE_HEAD"):
        git(wt, "merge", "--abort")
    if git(wt, "symbolic-ref", "-q", "--short", "HEAD", check=False).stdout.strip() != branch:
        git(wt, "checkout", "-q", branch)


def add_to_section(report, number, line):
    """Add one line at the end of the `## <number>` section of a handoff document."""
    text = Path(report).read_text(encoding="utf-8")
    m = re.search(rf"^## {number} .*?(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise RuntimeError(f"{report} has no section {number}")
    body = m.group(0).rstrip("\n") + f"\n{line}\n"
    Path(report).write_text(text[:m.start()] + body + ("\n" + text[m.end():] if text[m.end():] else ""), encoding="utf-8")


def fold(wt, branch, base, checks, remote, report):
    """Squash the fixup! commits of an unpushed task branch; the branch moves only when all of it holds."""
    leftovers(wt, branch)
    subjects = out(wt, "log", "--format=%s", f"{base}..{branch}").splitlines()
    if not any(s.startswith("fixup!") for s in subjects):
        return "FOLD: NONE"
    if out(wt, "status", "--porcelain", "--untracked-files=no"):
        return "FOLD: SKIPPED (uncommitted changes in the worktree)"
    if remote in out(wt, "remote").splitlines():
        r = git(wt, "ls-remote", "--heads", remote, f"refs/heads/{branch}", check=False)
        if r.returncode:
            return f"FOLD: SKIPPED (cannot read {remote})"
        if r.stdout.strip():
            return "FOLD: SKIPPED (pushed)"
    if report and not re.search(r"^## 4 ", Path(report).read_text(encoding="utf-8"), re.M):
        raise RuntimeError(f"{report} has no section 4")
    start = sha(wt, branch)

    def back(why):
        git(wt, "checkout", "-q", "--force", branch)
        return f"FOLD: SKIPPED ({why})"

    # All of it happens on a detached HEAD: a run killed at any point leaves the branch where it was.
    git(wt, "checkout", "-q", "--detach", start)
    r = subprocess.run(["git", "-C", str(wt), "-c", "rebase.updateRefs=false", "rebase", "-q", "-i", "--autosquash", "--no-rebase-merges", base],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       env={**os.environ, "GIT_SEQUENCE_EDITOR": ":", "GIT_EDITOR": ":"})
    if r.returncode:
        paths = out(wt, "diff", "--name-only", "--diff-filter=U").split("\n")
        git(wt, "rebase", "--abort", check=False)
        return back("conflict in " + ", ".join(p for p in paths if p) if any(paths)
                    else "rebase failed: " + (r.stderr.strip().splitlines() or ["no reason given"])[-1])
    if out(wt, "rev-parse", f"{start}^{{tree}}") != out(wt, "rev-parse", "HEAD^{tree}"):
        return back("tree changed")
    commits = out(wt, "rev-list", "--reverse", f"{base}..HEAD").split()
    subjects = [out(wt, "log", "-1", "--format=%s", c) for c in commits]
    if any(s.startswith("fixup!") for s in subjects):
        return back("a fixup! commit is left: the commit it fixes is not in the branch")
    for c, subject in zip(commits, subjects):
        git(wt, "checkout", "-q", "--force", "--detach", c)  # a check may rewrite a tracked file
        for cmd in checks:
            print(f"CHECK {c[:9]} {cmd}", flush=True)
            if subprocess.run(tempo_os.shell(cmd), cwd=wt, stdin=subprocess.DEVNULL).returncode:
                return back(f"{subject} fails {cmd}")
    if git(wt, "update-ref", "-m", "tempo fold", f"refs/heads/{branch}", commits[-1], start, check=False).returncode:
        return back("the branch moved during the fold")
    git(wt, "checkout", "-q", "--force", branch)
    done = f"FOLD: DONE  HEAD: {commits[-1]}  FROM: {start}  COMMITS: {len(commits)}"
    if report:
        proof = ("each green on " + ", ".join(f"`{c}`" for c in checks)) if checks else "no check given"
        add_to_section(report, 4, f"- FOLD: {start} -> {commits[-1]}, {len(commits)} commits, same tree, {proof}")
    return "\n".join([done, *subjects])


def pushed_local(repo):
    for r in out(repo, "for-each-ref", "--format=%(refname)", "refs/remotes").splitlines():
        parts = r.split("/", 3)
        if len(parts) == 4 and parts[3].startswith(LOCAL_PREFIX):
            print(f"PUSHED {parts[2]}/{parts[3]}")


def main():
    return tempo_state.not_imported_exit(_main)


def _main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    pr = sp.add_parser("prune")
    pr.add_argument("--repo", default=".")
    pr.add_argument("--task-branch", required=True)
    pr.add_argument("--base-branch")
    pr.add_argument("--branch", action="append", default=[])
    pr.add_argument("--glob", action="append", default=[])
    pr.add_argument("--from", dest="extra", action="append", default=[])
    pr.add_argument("--dry-run", action="store_true")
    sw = sp.add_parser("sweep")
    sw.add_argument("--repo", default=".")
    sw.add_argument("--wo-pattern", action="append")
    sw.add_argument("--repro-pattern", action="append")
    sw.add_argument("--dry-run", action="store_true")
    sh = sp.add_parser("shipped")
    sh.add_argument("--repo", default=".")
    sh.add_argument("--branch", required=True)
    sh.add_argument("--pr")
    sh.add_argument("--dry-run", action="store_true")
    pu = sp.add_parser("pushed")
    pu.add_argument("--repo", default=".")
    fi = sp.add_parser("finish")
    fi.add_argument("--repo", default=".")
    fi.add_argument("--task", required=True)
    fi.add_argument("--wo-pattern", action="append")
    fi.add_argument("--repro-pattern", action="append")
    fi.add_argument("--remote", default="origin")
    fi.add_argument("--cfg")
    fi.add_argument("--worktree-root")
    fi.add_argument("--worktrees-only", action="store_true")
    fi.add_argument("--from", dest="extra", action="append", default=[])
    fi.add_argument("--dry-run", action="store_true")
    fo = sp.add_parser("fold")
    fo.add_argument("--worktree", required=True)
    fo.add_argument("--task-branch", required=True)
    fo.add_argument("--base", required=True)
    fo.add_argument("--check", action="append", default=[])
    fo.add_argument("--remote", default="origin")
    fo.add_argument("--report")
    a = p.parse_args()
    try:
        if a.cmd == "fold":
            print(fold(Path(a.worktree), a.task_branch, a.base, a.check, a.remote, a.report))
            return 0
        repo = Path(a.repo)
        if a.cmd == "prune":
            globs = [fill(g, a.task_branch) for g in a.glob] or ([] if a.branch else [fill(g, a.task_branch) for g in WO_PATTERNS + REPRO_PATTERNS])
            prune(repo, a.task_branch, a.base_branch, a.branch, globs, a.extra, a.dry_run)
        elif a.cmd == "shipped":
            shipped(repo, a.branch, a.pr, a.dry_run)
        elif a.cmd == "pushed":
            pushed_local(repo)
        elif a.cmd == "finish":
            patterns = (a.wo_pattern or WO_PATTERNS) + (a.repro_pattern or REPRO_PATTERNS)
            finish(repo, a.task, patterns, a.remote, a.cfg, a.dry_run, a.worktrees_only, a.extra, a.worktree_root)
        else:
            patterns = (a.wo_pattern or WO_PATTERNS) + (a.repro_pattern or REPRO_PATTERNS)
            root = Path(out(repo, "rev-parse", "--show-toplevel"))
            unread = []
            states = tempo_state.tasks(root, unreadable=unread)
            for folder, e in list(unread):
                why = isinstance(e, tempo_state.NotImported) and tempo_state.never_taken(folder)
                if why:  # no task of this repo
                    print(f"WARN {folder}: {why}", file=sys.stderr)
                    unread.remove((folder, e))
            if unread:  # before anything is deleted
                folder, e = unread[0]
                if isinstance(e, tempo_state.NotImported):
                    raise e
                raise RuntimeError(f"{folder}: the task's state cannot be read: {e}")
            # slices before their parent: the parent's prune deletes a slice's task branch, and the slice's own
            # prune needs that branch to check its work-order branches against
            for f, s in sorted(states, key=lambda x: (not x[1].get("parent"), x[0])):
                task = s.get("task_branch")
                if s.get("stage") != "DONE" or not task:
                    continue
                print(f"# {f.name} {task}")
                globs = list(dict.fromkeys(fill(g, task) for g in patterns))
                prune(repo, task, s.get("base_branch"), slice_branches(root, s), globs, [], a.dry_run)
                if s.get("pr"):
                    shipped(repo, task, s["pr"], a.dry_run)
    except (RuntimeError, OSError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
