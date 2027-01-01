#!/usr/bin/env python3
"""TEMPO landing: finishes what a task leaves for after its merge. Standard library only, plus `git` and `gh`.

It asks GitHub one thing: whether each recorded PR merged. It never reads checks, uses no model and needs no session.
Merged means that the merge commit is in the FINAL base branch: a PR merged into the PR below it lands once that one
is in the base too. Once a task's main PR landed, its staged local docs are applied. Once no PR and no follow-up of the
task is open, its ticket moves to `sync.merged`, a task an older TEMPO left waiting on its merge ends DONE, and
`tempo_branches.py finish` removes its worktrees and branches. A workspace task lands as a whole: each child in its own
repo, the ticket and the workspace docs once every child landed.

The scheduled job of `tempo_notify.py` runs `run --scheduled` after each tick; /tempo:cleanup runs `run --repo`.
What was done is kept in the task's state (`landing`), so a second run does nothing again, and one that was cut short
goes on where it was. One landing runs at a time on a machine.

Usage: tempo_land.py <command> [args]
  run    [--repo R] [--task DIR]... [--dry-run] [--docs-only]
                                   --repo (default: this checkout): every task of it that is DONE or only waits on
                                   its merge, tasks without a PR too: their worktrees and branches whose work is safe go.
                                   --task: this one only, also while its own session is at CI-WAIT. --dry-run changes
                                   nothing. --docs-only applies the docs of a task that was dropped, nothing else.
  run    --scheduled               every task of this machine that waits on a merge, and nothing else. It leaves a
                                   task alone that a live session or fleet supervisor finishes by itself. What failed
                                   for want of the network or a login, or a PR that `gh` cannot read, is tried again
                                   later, at growing intervals.
  note                             what the last message of a run says on the time after the merge. LANDING: JOB, or
                                   LANDING: BY-HAND when no scheduled job is installed, it stopped, was installed with
                                   the landing turned off, or cannot read GitHub. Exit 0
  probe                            what this process can reach: `gh`, and the ticket tool of each checkout that moves
                                   tickets at the merge. One JSON line. The install step runs it from the job itself.

Lines of `run`, each `<WORD>: <project>/<task> ...`:
  LANDED: <url> in <branch>            its merge commit is in the final base branch
  OPEN: <url> | CLOSED: <url>          not merged; a main PR that closed unmerged lands nothing
  HOLD: <why>                          merged but not in the final base yet, a follow-up is open, or the like
  DOCS: | TICKET: | CLEANUP: <line>    what tempo_docs.py apply, tempo_config.py sync and tempo_branches.py finish said
  ENDED: DONE                          a task that still waited on its PR
  RETRY: <what failed>                 the next run tries it again
  LEFT: <what>                         a person has to look: a local doc they changed or that conflicts, a ticket that
                                       could not be moved, work that never shipped, a PR that merged into a branch
                                       which had merged or closed already. It is on /tempo:waiting until a later run finds it gone
  LAND: <n> landed, <n> open, <n> to retry, <n> left

A PR that closed unmerged is looked at again every 6 hours for 14 days: one that was opened again lands as any other.
A local doc that the person changed since the task staged its copy is skipped and listed, never merged over.
The ticket moves only from a status TEMPO itself gave it (sync.start, sync.pr), so a ticket someone moved on since stays
where it is. A branch that an open PR or a waiting task builds on is kept, and tried again later.
TEMPO_LAND=0 turns the scheduled run off; the job keeps the value it was installed with.
Exit 0; 1 when the landing of another process did not end in time; 4 when old files wait for the import.
"""
import argparse
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_branches  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
import tempo_ticket  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

DOCS = HERE.parents[1] / "docs" / "scripts" / "tempo_docs.py"
PR_URL = re.compile(r"^https?://([^/]+)/([^/]+/[^/]+)/pull/(\d+)")
FIELDS = "state,mergeCommit,headRefOid,headRefName,baseRefName"
WATCHING = re.compile(r"CI-WAIT: (?:watch PR|the fleet watches|children watch their PRs)")
OTHER_FLOWS = ("QA", "INV")
STEP_MAX = 120         # seconds one script it calls may take
GIT_MAX, TEARDOWN_MAX = 60, 120  # seconds, in the scheduled run: well below tempo_notify.LAND_MAX, so one task that hangs
#                                  is put off and the others still land
CHAIN = 25             # PRs of one stack followed at most
TICKET_TRIES = 24      # about a day; a ticket that cannot be moved this often is left to the person
RETRY_MINUTES = (5, 15, 60)
JOB_FILE = "land.json"  # in <cache>/notify: what the scheduled job could reach when it last asked


class Unread(Exception):
    """GitHub, git or a TEMPO script gave no answer: nothing is known, and nothing is done on it."""


# ---------------------------------------------------------------- what it asks

def gh(*args):
    """What `gh` prints. Unread when it fails."""
    try:
        r = subprocess.run(["gh", *map(str, args)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unread(f"gh: {e}") from e
    if r.returncode:
        raise Unread("gh: " + (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1])
    return r.stdout


def gh_json(*args):
    try:
        return json.loads(gh(*args) or "null")
    except ValueError as e:
        raise Unread("gh printed no JSON") from e


def cfg(repo, *args):
    """What tempo_config.py prints for `repo`."""
    try:
        return tempo_procs.cfg(repo, *args)
    except subprocess.CalledProcessError as e:
        raise Unread("tempo_config.py: " + ((e.stderr or e.stdout or "").strip().splitlines() or [f"exit {e.returncode}"])[-1]) from e
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        raise Unread(f"tempo_config.py: {e}") from e


def state(*args):
    """One tempo_state.py command. Unread when it refuses."""
    r = script(HERE / "tempo_state.py", "--no-import", *args)
    if r.returncode:
        raise Unread("tempo_state.py: " + ((r.stderr or r.stdout).strip().splitlines() or [f"exit {r.returncode}"])[-1])
    return r.stdout


def script(path, *args):
    try:
        return subprocess.run([sys.executable, str(path), *map(str, args)], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=STEP_MAX)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unread(f"{path.name}: {e}") from e


class Stranded(str):
    """Why a merged PR reaches the final base only once a person does something."""


class Reads:
    """What one run already read: each PR, config and final branch is asked for once."""

    def __init__(self):
        self.prs, self.configs, self.defaults = {}, {}, {}
        self.asked = self.failed = 0
        self.why = None

    def config(self, repo):
        key = str(repo)
        if key not in self.configs:
            try:
                self.configs[key] = json.loads(cfg(repo, "resolve"))["config"]
            except (ValueError, KeyError) as e:
                raise Unread(f"tempo_config.py: {e}") from e
        return self.configs[key]

    def view(self, url):
        """The PR's fields, or the Unread that asking for it gave."""
        if url not in self.prs:
            self.asked += 1
            try:
                self.prs[url] = gh_json("pr", "view", url, "--json", FIELDS)
            except Unread as e:
                self.failed += 1
                self.why = str(e)
                self.prs[url] = e
        return self.prs[url]

    def fetch(self, urls):
        """Read many PRs a few at a time."""
        urls = [u for u in dict.fromkeys(urls) if u not in self.prs]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.view, urls))

    def finals(self, host, repo, checkout):
        """The branches of `repo` that a PR's work ends in: its default branch, and what the config names."""
        names = []
        if checkout:
            c = self.config(checkout)
            names = [(c.get("git") or {}).get("base_branch"), (c.get("pr") or {}).get("base")]
        if repo not in self.defaults:
            self.defaults[repo] = gh("api", *on(host), f"repos/{repo}", "--jq", ".default_branch").strip()
        return list(dict.fromkeys(n for n in [*names, self.defaults[repo]] if n))


def on(host):
    return [] if host == "github.com" else ["--hostname", host]


def holds(host, repo, ref, commit):
    """Whether `ref` of the repo on GitHub holds the commit."""
    said = gh("api", *on(host), f"repos/{repo}/compare/{quote(ref)}...{commit}", "--jq", ".status").strip()
    return said in ("behind", "identical")


def made_here(branch):
    """Whether a task made the branch: its work still has to reach the base, with a PR not opened yet."""
    return any(s.get("task_branch") == branch and s.get("flow") not in OTHER_FLOWS for _, s in tempo_state.tasks())


def landed_in(url, pr, checkout, reads):
    """(the final branch that holds the merged PR, the commit it holds it in), or (None, why not yet). Where the PR
    merged into the branch of another PR, that one is followed, however it was merged: its head must hold the commit."""
    host, repo, _ = PR_URL.match(url).groups()
    finals = reads.finals(host, repo, checkout)
    commit, base = (pr.get("mergeCommit") or {}).get("oid"), pr.get("baseRefName")
    if not commit or not base:
        raise Unread("GitHub gives no merge commit yet")
    for _ in range(CHAIN):
        if base in finals:
            return (base, commit) if holds(host, repo, base, commit) else (None, f"its merge is no longer in {base}")
        above = [p for p in gh_json("pr", "list", "-R", repo if host == "github.com" else f"{host}/{repo}", "--head", base,
                                    "--state", "all", "--json", FIELDS + ",isCrossRepository") or []
                 if not p.get("isCrossRepository")]
        if not above and not made_here(base):  # a branch no PR brings anywhere: the run was given it as its base
            return (base, commit) if holds(host, repo, base, commit) else (None, f"its merge is no longer in {base}")
        step = next((p for p in above if p.get("state") == "MERGED" and (p.get("mergeCommit") or {}).get("oid")
                     and holds(host, repo, p["headRefOid"], commit)), None)
        if not step:
            for final in finals:  # brought there some other way
                if holds(host, repo, final, commit):
                    return final, commit
            if above and not any(p.get("state") == "OPEN" for p in above):
                how = f"after {base} itself had merged" if any(p.get("state") == "MERGED" for p in above) else \
                    f"but the PR of {base} was closed without a merge"
                return None, Stranded(f"merged into {base}, {how}: its work is not in {finals[0]}. "
                                      f"Open a new PR from {base} into {finals[0]}")
            return None, f"merged into {base}, which is not in {finals[0]} yet"
        commit, base = step["mergeCommit"]["oid"], step["baseRefName"]
    raise Unread("too many PRs above each other")


def verdict(entry, root, reads):
    """What became of one recorded PR: {state: OPEN|MERGED|CLOSED|None, final, commit, head, branch, why}."""
    url = str(entry.get("url") or "")
    out = {"state": None, "final": None, "commit": None, "head": None, "branch": None, "why": None}
    if not PR_URL.match(url):
        return {**out, "why": f"{url} is not the URL of a pull request"}
    pr = reads.view(url)
    if isinstance(pr, Unread):
        return {**out, "why": str(pr)}
    out.update(state=pr.get("state"), head=pr.get("headRefOid"), branch=pr.get("headRefName"))
    if out["state"] == "MERGED":
        checkout = entry.get("checkout")
        try:
            final, more = landed_in(url, pr, (checkout if Path(checkout).is_dir() else None) if checkout else root, reads)
        except Unread as e:
            return {**out, "why": str(e), "unread": True}
        out["final"], out["commit" if final else "why"] = final, more
    return out


# ---------------------------------------------------------------- the task

def root_of(d):
    """The checkout (or workspace) that holds the task folder <root>/.tempo/<id>."""
    return Path(d).parent.parent


def name_of(d):
    return f"{root_of(d).name}/{Path(d).name}"


def parked(st):
    """A task that nothing but its PR holds: at CI-WAIT with its watch, or on pr.md, where TEMPO 0.54.0 or older left a
    merge wait or a GATE-PR."""
    if st.get("status") == "WAITING-ON-JORGE":
        return st.get("stage") in ("SHIP", "CI-WAIT") and Path(st.get("waiting") or "").name == "pr.md"
    return st.get("status") == "RUNNING" and st.get("stage") == "CI-WAIT" and bool(WATCHING.match(st.get("next") or ""))


def done(st):
    return st.get("status") == "DONE" or (st.get("stage") == "DONE" and st.get("status") not in ("DROPPED", "RUNNING"))


def finishes_itself(d, st, kids):
    """Whether a live session, or the supervisor of a headless fleet worker, sees the merge and ends the task."""
    # only a RUNNING one has a watch: a session whose task waits on the person ended its turn
    if any(s and s.get("status") == "RUNNING" for s in [st, *(k for _, k in kids)]) \
            and tempo_state.live_session([d, *(k for k, _ in kids)]):
        return True
    key = st.get("fleet")
    rec = tempo_state.record("fleet", key) if key else None
    if not rec or rec.get("backend") != "headless" or not rec.get("supervisor_pid"):
        return False
    pid = rec["supervisor_pid"]
    return tempo_procs.alive(pid, rec.get("supervisor_start"), tempo_procs.start_table([pid]))


def children(d, st):
    """[(folder, state)] of a workspace task's children, those dropped from the plan left out. The slices of a split
    task are in its own .tempo/ and have no landing of their own: `finish` takes them with it."""
    out = []
    for c in (st.get("children") or {}).values():
        f = Path(c.get("folder") or "")
        if c.get("dropped") or not c.get("folder") or f.parent.resolve() == Path(d).parent.resolve():
            continue
        cs = tempo_state.read(f) if f.is_dir() else None
        if (cs or {}).get("status") != "DROPPED":
            out.append((f, cs))
    return out


def staged(d, layer):
    f = Path(d) / layer
    return f.is_dir() and any((f / x).exists() for x in ("new", "deleted.txt", "acks.txt"))


def unread_prs(st):
    return [e for e in st.get("prs") or [] if (e.get("state") or "OPEN") not in ("MERGED", "CLOSED")]


def put_off(st, url, now):
    """Whether a PR that `gh` could not read is not asked for again yet."""
    return now < float((((st.get("landing") or {}).get("unread") or {}).get(url) or {}).get("next") or 0)


def to_ask(st, waits, now):
    """The PRs of a task whose merge the scheduled run still has to look at: the open ones, those that closed a short while
    ago and may be opened again, and those a session recorded as merged without landing them, which tempo_state.py marks
    `pending` and a task parked at its merge shows itself."""
    here = st.get("landing") or {}
    closed = {u for u, x in (here.get("closed") or {}).items() if x["next"] <= now < x["until"]}
    return unread_prs(st) + [e for e in st.get("prs") or [] if e.get("state") == "CLOSED" and e["url"] in closed
                             or e.get("state") == "MERGED" and (waits or here.get("pending")) and e["url"] not in (here.get("prs") or {})]


def due(st, kids, scheduled, now):
    """Whether a task has something to land. For the scheduled run, a DONE task whose PRs an older TEMPO recorded as merged
    is settled."""
    found = [s for s in [st, *(k for _, k in kids)] if s]
    if st.get("flow") in OTHER_FLOWS or not any(s.get("prs") for s in found):
        return False
    here = st.get("landing") or {}
    if scheduled:
        if any(not put_off(s, e["url"], now) for s in found for e in to_ask(s, parked(st), now)):
            return True
        # a child's record counts too: a run that was cut short may have written that one only
        return not here.get("done") and any((s.get("landing") or {}).get("prs") for s in found) \
            and now >= float(here.get("next") or 0)
    return any(to_ask(s, False, now) for s in found) or not here.get("done") or bool(here.get("left"))


def later(here, at):
    """Put the next try off, at growing intervals."""
    if at >= float(here.get("next") or 0):
        n = int(here.get("tries") or 0)
        here.update(tries=n + 1, next=at + 60 * RETRY_MINUTES[min(n, len(RETRY_MINUTES) - 1)])


class Landing:
    """The landing of one task with no parent."""

    def __init__(self, d, st, kids, reads, say, dry=False, own=False):
        self.d, self.st, self.kids, self.reads, self.dry, self.own = Path(d), st, kids, reads, dry, own
        self.out = lambda word, text, d=None: say(f"{word}: {name_of(d or self.d)} {text}")
        self.retry, self.left, self.landed, self.open = [], [], 0, 0
        self.held = 0  # of `retry`, the PRs that only wait for the PR below them
        self.asked_for, self.by_hand = False, True  # --task: its own session is at it; not the scheduled job

    def again(self, what, d=None):
        self.retry.append(what)
        self.out("RETRY", what, d)

    def leave(self, what, d=None):
        self.left.append(what if d in (None, self.d) else f"{name_of(d)}: {what}")
        self.out("LEFT", what, d)

    # -- the PRs

    def read_prs(self, d, st):
        """[(entry, verdict)] of one task folder, and what GitHub said recorded in its state."""
        known = (st.get("landing") or {}).get("prs") or {}
        found, at = [], time.time()
        for e in st.get("prs") or []:
            v = known.get(e["url"])
            if not (v and v.get("final")):
                v = {"state": None, "final": None, "put_off": True} if not self.by_hand and put_off(st, e["url"], at) \
                    else verdict(e, root_of(d), self.reads)
            found.append((e, v))
        for e, v in found:
            if v.get("put_off"):
                continue
            if v["state"] is None:  # its recorded state stays, so the next run asks again
                self.out("RETRY", f"{e['url']}: {v['why']}", d)
            elif v.get("unread"):
                self.again(f"{e['url']}: {v['why']}", d)
            elif v["state"] == "MERGED":
                if v["final"]:
                    if (known.get(e["url"]) or {}).get("final") and not self.by_hand:
                        continue  # said by the run that found it
                    self.landed += 1
                    self.out("LANDED", f"{e['url']} in {v['final']}", d)
                elif isinstance(v["why"], Stranded):
                    self.leave(f"{e['url']}: {v['why']}", d)
                else:
                    self.out("HOLD", f"{e['url']}: {v['why']}", d)
                    self.retry.append(f"{e['url']}: {v['why']}")
                    self.held += 1
            else:
                self.open += v["state"] == "OPEN"
                self.out(v["state"], e["url"], d)
        if self.dry:
            return found

        def record(s):
            changed = False
            for e in s.get("prs") or []:
                v = next((v for x, v in found if x["url"] == e["url"]), None)
                if not v or v.get("put_off"):
                    continue
                if v["state"] is None:
                    if not self.by_hand:
                        later(s.setdefault("landing", {}).setdefault("unread", {}).setdefault(e["url"], {}), at)
                        changed = True
                    continue
                here = s.get("landing") or {}
                if (here.get("unread") or {}).pop(e["url"], None):
                    changed = True
                    if not here["unread"]:
                        del here["unread"]
                    if not here:
                        del s["landing"]
                changed = tempo_state.note_closed(s, e, v["state"]) or changed
                if (e.get("state") or "OPEN") != v["state"]:  # one that was opened again is open again
                    e["state"], changed = v["state"], True
                if v["state"] == "MERGED":
                    keep = {k: v[k] for k in ("state", "final", "commit", "head", "branch")}
                    prs = s.setdefault("landing", {}).setdefault("prs", {})
                    if prs.get(e["url"]) != keep:
                        prs[e["url"]], changed = keep, True
                        s["landing"].pop("done", None)
                    if s["landing"].pop("pending", None):
                        changed = True
            return changed
        tempo_state.change(d, record)
        return found

    def settled(self, d, st, found):
        """Whether nothing of this task folder is open any more and its main PR landed."""
        if not found:  # a child that needed no change
            return done(st)
        main = tempo_state.main_pr(st)
        head = next((v for e, v in found if main and e["url"] == main["url"]), found[0][1])
        follow = [f for f in st.get("followups") or [] if f.get("status") == "OPEN"]
        for f in follow:
            self.out("HOLD", f"follow-up {f['id']} is open: {f['text']}", d)
        return bool(head["final"]) and not follow and all(v["final"] or v["state"] == "CLOSED" for _, v in found)

    # -- the steps

    def docs(self, d, st, found):
        """Apply the staged local docs of one task folder, once its main PR landed."""
        main = tempo_state.main_pr(st)
        if not next((v["final"] for e, v in found if not main or e["url"] == main["url"]), None):
            return
        merges, before = sorted(e["url"] for e, v in found if v["final"]), (st.get("landing") or {}).get("docs") or {}
        if not self.by_hand and before.get("for") == merges:  # applied at this merge: the next one applies again
            self.left += before.get("left") or []
            return
        had, tried = len(self.left), len(self.retry)
        self.apply_layers(d, found)
        if not self.dry and len(self.retry) == tried:
            left = self.left[had:]
            tempo_state.change(d, lambda s: s.setdefault("landing", {}).update(docs={"for": merges, "left": left}))

    def apply_layers(self, d, found):
        root = root_of(d)
        for layer, role in (("docs", "repo"), ("docs-package", "package")):
            if not staged(d, layer):
                continue
            try:
                at = json.loads(cfg(root, "docs", "--format", "json"))
                place = next((x["home_abs"] for x in at.get("layers") or [] if x.get("role") == role), None)
                if not place or (role == "repo" and not at.get("home_local")):
                    self.leave(f"{layer}: no local docs home to apply it to", d)
                    continue
                where = ["--home", place]
                if role == "repo":
                    folders = [at.get("adr_abs"), *(Path(place).parents[len(Path(at["home"]).parts) - 1] / a["adr"]
                                                    for a in at.get("adr_areas") or [])]
                    where += [x for f in folders if f for x in ("--adr", f)]
                else:
                    where += ["--layer", "package"]
                self.apply(d, ["--repo", root, "--sha", self.docs_commit(root, found), *where])
            except (Unread, RuntimeError, ValueError, KeyError, IndexError) as e:
                self.again(f"{layer}: {e}", d)

    def docs_commit(self, root, found):
        """The newest commit of this repo's final branch that the docs describe, fetched first."""
        tempo_branches.git(root, "fetch", "--quiet", "origin", check=False)
        here = [(e, v) for e, v in found if v["final"] and not e.get("checkout")] or [(e, v) for e, v in found if v["final"]]
        for _, v in reversed(here):
            if tempo_branches.sha(root, v["commit"]):
                return v["commit"]
        for _, v in reversed(here):
            if tempo_branches.sha(root, f"refs/remotes/origin/{v['final']}"):
                return f"origin/{v['final']}"
        raise Unread("the merge commit is not in this checkout, and neither is its base")

    def apply(self, d, args):
        r = script(DOCS, "apply", "--task-dir", d, "--keep-changed", *args, *(["--dry-run"] if self.dry else []))
        if r.returncode:
            raise Unread((r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1])
        for line in r.stdout.splitlines():
            if line.startswith(("CONFLICT ", "CONFLICT-KNOWN ")) or " changed in your checkout" in line:
                self.leave(f"local doc: {line}", d)
            else:
                self.out("DOCS", line, d)

    def workspace_docs(self):
        if staged(self.d, "docs-workspace"):
            ws = root_of(self.d)
            try:
                self.apply(self.d, ["--workspace", ws, "--home", ws / ".tempo" / "docs"])
            except Unread as e:
                self.again(f"docs-workspace: {e}")

    def sync(self, repo, text):
        """The lines of one ticket's move, and whether it is where it should be. Unread when the tracker cannot be read."""
        lines = cfg(repo, "sync", "merged", "--forward", "--text", text, *(["--check"] if self.dry else [])).splitlines()
        lines = [x for x in lines if x.strip()]
        for line in lines:
            self.out("TICKET", line)
        return lines, not any(x.startswith("WARN:") for x in lines)

    def title(self):
        return tempo_state.ticket_title(self.st.get("task"), self.st.get("title"))

    def ticket(self):
        """Move the ticket once, and with a ledger each card whose items are all done."""
        if self.st.get("parent") or self.st.get("no_sync") or "merged" in (self.st.get("synced") or {}):
            return
        repo = root_of(self.d)
        tried = int((self.st.get("landing") or {}).get("ticket_tries") or 0)
        try:
            m = re.search(r"^TICKET: (\S+)", cfg(repo, "ticket", "--text", self.title()), re.M)
            key = m.group(1) if m else "NONE"
            if key == "NONE":
                return
            ok, result = True, None
            led = tempo_ticket.load(repo / ".tempo", key)
            if led:
                for card in tempo_ticket.cards(led, key):
                    left = tempo_ticket.not_done(led, key, card)
                    if any(x["card"] == card and x["event"] == "merged" for x in led["moves"]):
                        continue
                    if left:
                        self.out("TICKET", f"HOLD: {card}, not done: {', '.join(i['id'] for i in left)}")
                        if card == key:
                            result = "HOLD: " + ", ".join(i["id"] for i in left)
                        continue
                    if left is None:
                        continue
                    lines, moved = self.sync(repo, f"#{card}" if card.isdigit() else card)
                    ok = ok and moved
                    if card == key:
                        result = "; ".join(lines)
                    if moved and not self.dry and any(x.startswith(("MOVED:", "SYNC: OK")) for x in lines):
                        with contextlib.redirect_stdout(io.StringIO()):
                            tempo_ticket.main(["moved", str(repo / ".tempo"), key, "--card", card, "--event", "merged"])
            else:
                lines, ok = self.sync(repo, self.title())
                result = "; ".join(lines)
            why = None if ok else "the ticket was not moved"
        except Unread as e:
            ok, result, why = False, f"WARN: {e}", str(e)
        if self.dry:
            return
        if not ok and tried + 1 < TICKET_TRIES:
            self.again(f"ticket: {why}")
            tempo_state.change(self.d, lambda s: s.setdefault("landing", {}).update(ticket_tries=tried + 1))
            return
        if not ok:
            self.leave(f"ticket: {why}; {TICKET_TRIES} tries. Move it by hand")
        at = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        tempo_state.change(self.d, lambda s: s.setdefault("synced", {}).update(merged={"at": at, "result": result}))

    def end(self, d, st):
        """End a task that is parked at the merge it now has, with its services and processes."""
        if done(st):
            return True
        if not (parked(st) or (self.asked_for and st.get("status") == "RUNNING" and st.get("stage") in ("SHIP", "CI-WAIT"))):
            self.out("HOLD", f"it is at work ({st.get('stage')}): its own session ends it", d)
            return False
        if self.dry:
            self.out("ENDED", "would be DONE", d)
            return True
        try:
            if st.get("status") == "WAITING-ON-JORGE":
                state("wait", d, "--clear")
            state("set", d, "--stage", "DONE")
        except Unread as e:
            self.again(str(e), d)
            return False
        if st.get("parent") and Path(st["parent"]).is_dir():
            with contextlib.suppress(Unread):  # a list of the children, which the next change writes again
                state("tracker", st["parent"])
        self.out("ENDED", "DONE", d)
        return True

    def cleanup(self, d, found):
        """`finish` of one task folder, against the final base of its main PR."""
        root = root_of(d)
        if not (root / ".git").exists():
            return  # a workspace: only its children have worktrees and branches
        st = self.st if d == self.d else next(s for k, s in self.kids if k == d)
        main = tempo_state.main_pr(st) if st.get("prs") else None
        # a task branch under an open PR, and the remote copy of a merged one, are no work that got lost
        safe = {f"KEPT {v['branch']} " for _, v in found if v["state"] == "OPEN"}
        final = next((v["final"] for e, v in found if v["final"] and (not main or e["url"] == main["url"])
                      and not e.get("checkout")), None)
        try:
            if not final and st.get("base_branch") and made_here(st["base_branch"]):
                # its own base is another task's branch: work that is only there never shipped
                final = (self.reads.config(root).get("git") or {}).get("base_branch") or tempo_branches.remote_default(root, "origin")
                if not final:
                    return self.out("HOLD", f"its base {st['base_branch']} is a task's branch, and the final base is not known", d)
            lines = finish(root, d, self.reads.config(root), self.dry, final,
                           [(v["branch"], v["head"]) for _, v in found if v["final"]])
        except (Unread, RuntimeError, OSError) as e:
            return self.again(f"cleanup: {e}", d)
        lost = [x for x in lines if x.startswith("KEPT ") and not (found and RETRY.search(x)) and UNSHIPPED.search(x)
                and not x.startswith(tuple(safe)) and not re.search(r"\(PR \S+ (?:merged|closed) into .* not there\)$", x)]
        for line in lines:
            if line.startswith("KEPT ") and found and (RETRY.search(line) or (
                    # free once the person switches away; a worktree that a person has to look at holds it until then
                    line.endswith(IN_USE) and not lost and not line.startswith(tuple(safe)))):
                self.again(line, d)
            elif line in lost:
                self.leave(line, d)
            elif not line.startswith("#"):
                self.out("CLEANUP", line, d)

    # -- all of it

    def run(self, docs_only=False):
        members = [(self.d, self.st), *self.kids]
        plain = self.st.get("flow") in OTHER_FLOWS  # it only looked at a PR
        read = [(d, st, self.read_prs(d, st) if st and not plain else []) for d, st in members]
        if not self.by_hand and any(v["state"] == "MERGED" for _, _, found in read for _, v in found):
            # before the steps: a run killed in one of them comes back to this task later, after the others
            tempo_state.change(self.d, lambda s: later(s.setdefault("landing", {}), time.time()))
        for d, st, found in read:
            if found:
                self.docs(d, st, found)
        if docs_only:
            return self
        ready = {d: bool(st) and self.settled(d, st, found) for d, st, found in read if d != self.d or found}
        whole = any(found for _, _, found in read) and all(ready.values())
        if whole:
            if self.kids:
                self.workspace_docs()
            self.ticket()
        ended = True
        for d, st, found in [*read[1:], read[0]]:  # the children first
            mine = whole and ended if d == self.d else ready[d]
            if mine and self.end(d, st):
                self.cleanup(d, found)
            elif st and done(st) and self.own:  # asked for by hand: what is safe goes, whatever its PRs do
                if not any(v["state"] == "MERGED" and not v["final"] for _, v in found):  # on HOLD: all of it stays
                    self.cleanup(d, found)
            elif mine:
                ended = False
        whole = whole and ended
        if not self.dry and any(found for _, _, found in read):
            self.close(whole, any(v["state"] == "MERGED" for _, _, found in read for _, v in found))
        return self

    def close(self, whole, merged):
        """Record how far it came: nothing more to do, or when to try again."""
        left, again, at = list(dict.fromkeys(self.left)), bool(self.retry), time.time()

        def record(s):
            if not (whole or again or merged):
                return False
            here = s.setdefault("landing", {})
            before = json.dumps(here, sort_keys=True)
            here["left"] = left
            if whole and not again:
                here.setdefault("done", dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
                here.pop("next", None), here.pop("tries", None)
            else:  # an open follow-up or a task at work is looked at again too
                later(here, at)
            return json.dumps(here, sort_keys=True) != before
        tempo_state.change(self.d, record, event={"ev": "land", "left": len(left), "retry": len(self.retry)})
        if whole or again or merged:
            self.ask(left, len(self.retry) > self.held)  # a PR on HOLD hides nothing that was left

    def ask(self, left, again):
        """Put what is left on the waiting list, as one item for each task, and take an older one off it."""
        mine = f"landing|{self.d}|"
        key = mine + hashlib.sha256("\n".join(sorted(left)).encode()).hexdigest()[:12] if left else None
        for a in tempo_state.asks():
            if a["key"].startswith(mine) and a["key"] != key and (left or not again):  # a step to try again may find it again
                tempo_state.change_ask(a["key"], lambda value, state: "CLOSED")
        if key:
            more = f" (and {len(left) - 1} more)" if len(left) > 1 else ""
            tempo_state.put_asks([{"key": key, "source": "landing", "kind": "cleanup", "item": {
                "where": name_of(self.d), "what": f"left after the merge: {left[0]}{more}", "from": "you", "who": "person",
                "answer": "/tempo:cleanup", "in": str(root_of(self.d)), "folder": str(self.d)}}])


# lines of `finish` that another run may settle, and those that name work found nowhere else
RETRY = re.compile(r"builds on it|could not|failed|not fetched|cannot be checked|moved while checking|remove refused")
IN_USE = "(checked out in a worktree)"
UNSHIPPED = re.compile(r"commits? not in|not there|uncommitted|submodule commits|neither in the base|locked|pushed after it|"
                       r"not one of the task's|folder gone|too many to copy")


def finish(root, d, config, dry, final=None, heads=()):
    """The lines of `tempo_branches.py finish` for the task folder d, with the names the config gives."""
    git = config.get("git") or {}
    pattern = lambda key: [git[key].replace("{nn}", "*")] if git.get(key) else []
    folds = []  # the tips that a fold squashed: a work-order branch may still sit on one
    for report in Path(d).glob("integration*.md"):
        folds += re.findall(r"FOLD: ([0-9a-f]{7,40}) ->", report.read_text(encoding="utf-8", errors="replace"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        tempo_branches.finish(root, d, pattern("work_order_branch") + ["{branch}-wo-*"] + pattern("repro_branch") + ["{branch}-repro"],
                              "origin", [*tempo_procs.config_python(), str(tempo_procs.CONFIG)], dry,
                              git.get("delete_merged_local_branches") is False, folds, git.get("worktree_root"),
                              final, heads)
    return out.getvalue().splitlines()


# ---------------------------------------------------------------- commands

def units(a):
    """[(folder, state, children)] of the tasks with no parent that this call looks at."""
    if a.task:
        out = {}
        for x in a.task:
            d = Path(x).resolve()
            st = tempo_state.read(d)
            if st is None:
                raise SystemExit(f"tempo_land: {x} holds no task")
            if st.get("parent") and not a.docs_only and tempo_state.read(st["parent"]):
                p = Path(st["parent"])
                if p.parent.resolve() == d.parent.resolve():
                    d, st = p, tempo_state.read(p)  # a slice goes with its parent
            out[str(d)] = (d, st)
        found = list(out.values())
    else:
        checkout = None
        if not a.scheduled:
            top = tempo_branches.git(a.repo, "rev-parse", "--show-toplevel", check=False)
            checkout = top.stdout.strip() if top.returncode == 0 and top.stdout.strip() else a.repo
        found = {}
        for d, st in tempo_state.tasks(checkout):
            parent = Path(st["parent"]) if st.get("parent") else None
            if parent:  # a workspace child lands with its parent, wherever that is; one whose parent is gone, alone
                up = tempo_state.read(parent) if parent.is_dir() else None
                if up and up.get("status") != "DROPPED":
                    d, st = parent, up
            found[str(Path(d).resolve())] = (d, st)
        found = list(found.values())
    return [(d, st, children(d, st)) for d, st in found]


def wanted(d, st, kids, a, now):
    if a.task:
        return True
    if not (done(st) or parked(st)):
        return False
    if not due(st, kids, a.scheduled, now) and (a.scheduled or (st.get("landing") or {}).get("done")):
        return False
    return done(st) or not finishes_itself(d, st, kids)


def cmd_run(a, say=print):
    if a.scheduled:
        if os.environ.get("TEMPO_LAND") == "0":
            job_record(off=True)
            return 0
        if job_seen().get("off"):
            job_record()
        # nobody is there to answer. No GIT_SSH_COMMAND: it would win over the key the person set in core.sshCommand
        os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")
        os.environ.setdefault("SSH_ASKPASS_REQUIRE", "never")
        os.environ.setdefault("GH_PROMPT_DISABLED", "1")
        tempo_branches.GIT_MAX, tempo_branches.TEARDOWN_MAX = GIT_MAX, TEARDOWN_MAX
    with tempo_state.lease("landing", wait=0 if a.scheduled else 120) as mine:
        if not mine:
            if not a.scheduled:
                say("LAND: another landing runs on this machine; run it again in a minute")
            return 0 if a.scheduled else 1
        reads, now = Reads(), time.time()
        todo = [u for u in units(a) if wanted(*u, a, now)]
        todo.sort(key=lambda u: float((u[1].get("landing") or {}).get("next") or 0))  # one just tried goes last
        reads.fetch([e["url"] for _, st, kids in todo for s in [st, *(k for _, k in kids)] if s for e in s.get("prs") or []
                     if PR_URL.match(str(e["url"])) and not (a.scheduled and put_off(s, e["url"], now))
                     and not (((s.get("landing") or {}).get("prs") or {}).get(e["url"]) or {}).get("final")])
        if a.scheduled and reads.asked:
            why = None
            if reads.failed == reads.asked:  # is it `gh`, or only PRs that are gone?
                try:
                    gh("api", "user", "--jq", ".login")
                except Unread as e:
                    why = str(e)
            job_record(why or "ok")
            if why:  # one line, not one for each PR at each tick
                say(f"LAND: GitHub cannot be read: {why}")
                return 0
        ran = []
        for d, st, kids in todo:
            job = Landing(d, st, kids, reads, say, a.dry_run, own=not a.scheduled and not a.task)
            job.asked_for, job.by_hand = bool(a.task), not a.scheduled
            try:
                job.run(a.docs_only)
            except (Unread, tempo_state.StoreError, RuntimeError, OSError) as e:
                if isinstance(e, tempo_state.NotImported):
                    raise
                job.again(f"{type(e).__name__}: {e}")  # one task never stops the landing of the others
            ran.append(job)
    say(f"LAND: {sum(j.landed for j in ran)} landed, {sum(j.open for j in ran)} open, {sum(bool(j.retry) for j in ran)} to retry, "
        f"{sum(len(j.left) for j in ran)} left")
    return 0


def job_file():
    return Path(tempo_procs.HOME_CACHE) / "notify" / JOB_FILE


def job_record(gh=None, off=False):
    """What the scheduled job could reach, or that it was installed with the landing turned off, for `note`."""
    try:
        import tempo_notify
        tempo_notify.write_json(job_file(), {"at": time.time(), **({"gh": gh} if gh else {}), **({"off": True} if off else {})})
    except OSError:
        pass


def job_seen():
    try:
        seen = json.loads(job_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = None
    return seen if isinstance(seen, dict) else {}


def cmd_note(a, say=print):
    import tempo_notify_install as install
    jobs, last = install.installed(), install.last_tick()
    seen = job_seen()
    try:
        quiet = (dt.datetime.now() - dt.datetime.strptime(last, install.STAMP)).total_seconds() / 60
    except ValueError:
        quiet = None
    every = install.tick_minutes(install.settings()) if jobs else 0
    if os.environ.get("TEMPO_LAND") == "0":
        why = "the landing is turned off here (TEMPO_LAND=0)"
    elif not jobs:
        why = "no scheduled job is installed (`/tempo:notify install` adds it)"
    elif quiet is None or quiet > max(60, 3 * every):
        why = f"the scheduled job has not run since {last}" if quiet is not None else "the scheduled job never ran"
    elif seen.get("off"):
        why = "the scheduled job was installed with TEMPO_LAND=0 (`/tempo:notify install` without it turns the landing on)"
    elif seen.get("gh") not in (None, "ok"):
        why = f"the scheduled job cannot read GitHub ({seen['gh']})"
    else:
        say("LANDING: JOB After the merge the scheduled job moves the ticket, applies the local docs and cleans up.")
        return 0
    say(f"LANDING: BY-HAND After the merge, run /tempo:cleanup: it moves the ticket, applies the local docs and cleans up. "
        f"Nothing does it by itself: {why}.")
    return 0


def probe():
    """{"gh": "ok" | why, "tickets": {checkout: "ok <key>" | why}}: reads only."""
    out = {"gh": "ok", "tickets": {}}
    try:
        gh("api", "user", "--jq", ".login")
    except Unread as e:
        out["gh"] = str(e)
    seen = {}
    try:
        found = tempo_state.tasks()
    except tempo_state.StoreError:  # the import still waits: `gh` is all there is to say
        found = []
    for d, st in reversed(found):
        if not st.get("parent"):
            seen.setdefault(root_of(d), []).append(tempo_state.ticket_title(st.get("task"), st.get("title")))
    for root, titles in seen.items():
        for title in titles[:20]:  # one ticket that syncs at the merge is enough to try the tool
            try:
                if not cfg(root, "sync", "merged", "--check", "--text", title).startswith("SYNC: DUE"):
                    continue
                key = re.search(r"^TICKET: (\S+)", cfg(root, "ticket", "--text", title), re.M).group(1)
                said = cfg(root, "ticket-state", key).strip()
            except (Unread, AttributeError) as e:
                out["tickets"][str(root)] = str(e)
                break
            out["tickets"][str(root)] = f"ok {key}" if not said.startswith("TICKET-STATE: UNKNOWN") else said[len("TICKET-STATE: "):]
            break
    return out


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_land.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("run")
    r.add_argument("--repo", default=".")
    r.add_argument("--task", action="append", default=[])
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--docs-only", action="store_true")
    r.add_argument("--scheduled", action="store_true")
    sp.add_parser("note")
    sp.add_parser("probe")
    a = p.parse_args(argv)
    if a.cmd == "run" and (a.docs_only and not a.task or a.scheduled and (a.task or a.dry_run)):
        p.error("--docs-only needs --task, and --scheduled takes no other option")

    def command():
        if a.cmd == "note":
            return cmd_note(a)
        if a.cmd == "probe":
            print(json.dumps(probe(), ensure_ascii=False))
            return 0
        tempo_state.require_import("tasks", "fleet", "campaign")
        return cmd_run(a)
    return tempo_state.not_imported_exit(command)


if __name__ == "__main__":
    sys.exit(main())
