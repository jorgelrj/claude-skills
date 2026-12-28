#!/usr/bin/env python3
"""TEMPO stale tasks: find task folders nobody will resume, drop them, archive them, or bring one back.

Standard library only, plus `gh` and git. The commands /tempo:stale, /tempo:drop and /tempo:resume read the lines
below; every refusal rule sits here.

Usage: tempo_stale.py <command> [args]
  scan     [--root DIR]... [--days N] [--offline]
                                   reads every registered task folder and every task under the roots, and lists the
                                   candidates (RUNNING, WAITING-ON-JORGE, FAILED or ABORTED, no parent) that have
                                   evidence. A child folder goes with its parent: its guards are on the parent's
                                   row, prefixed `child <key>: `, also those of a child that has ended without being
                                   DONE (FAILED, ABORTED, DROPPED); its evidence only while the child has not ended
                                   and the parent's children{} does not mark it dropped: an ended child adds its
                                   guards, never its evidence. Exit 0, even when every read failed.
  drop     [--task DIR]... [--guarded DIR]... [--why TEXT] [--days N] [--offline]
                                   scans the named tasks again, then drops each (tempo_state.py drop, the parent
                                   first, its children after it, only when the parent's drop worked). Refuses the
                                   whole call, changing nothing, when a --task is GUARDED, is not a candidate, or has
                                   no evidence and no --why. --guarded names a task Jorge said yes to past its guards
                                   (recorded in dropped.guards). --why TEXT is Jorge's own reason: no evidence needed.
  archive  --task DIR [--task DIR]... [--offline]
                                   moves DROPPED task folders to <checkout>/.tempo/archive/<id> through
                                   tempo_distill.archive_folder, children with their parent. Deletes nothing.
  revive   --task DIR [--task DIR]...
                                   revives a DROPPED task, then the children it dropped with it that are still DROPPED
                                   (tempo_state.py set --status RUNNING).
--days defaults to 14 (distill.stale_after_days); 0 gives no `idle` evidence. --offline reads neither gh, the ticket
tracker nor the remote: each such read is an UNVERIFIED line and counts for nothing.

Lines, one per line, in this order of kinds. <project> is the checkout's folder name, <child> the child folder's name.
  PRUNED: <dir>                                        a task whose folder is gone, now out of the list
  WARN fetch <checkout>: <why>                         git fetch failed; git evidence reads the last fetch
  PROJECT: <checkout> (<n> stale, <n> guarded)
  STALE <project>/<id> <STATUS>/<STAGE> | <evidence>; ...
  GUARDED <project>/<id> <STATUS>/<STAGE> | <evidence>; ... | guard: <guard>; ...
  UNVERIFIED <project>/<id> <what>: <why>              one per unread item of a candidate, after the project's rows
  TOTAL: <n> stale, <n> guarded, <n> read, <n> pruned
  DROPPED <project>/<id>: <why>
  REFUSED <project>/<id>[/<child>]: <reason>
  PARTIAL <project>/<id>: child <child> still <STATUS>
  Nothing was changed.
  ARCHIVED <project>/<id> -> <dest>                    a child: <project>/<id>/<child>
  NOT-ARCHIVED <project>/<id>: <reason>                a reason: status <S> | worktree still there <path> |
                                                       child <id> <S> | child <id> PR open #<n> |
                                                       child <id> PR state unknown #<n> | staged docs ... |
                                                       fleet worker <K> <STATUS> | it is a link to <path> ... |
                                                       it is not in <checkout>/.tempo ... | it is in the archive already
  FAILED <id>: <error>                                 printed by tempo_distill.archive_folder
  REVIVED <project>/<id>
Evidence: pr merged #<n> | pr closed #<n> | branch gone <branch> | work in base <branch> (merged|landed) |
ticket closed <KEY> (<state>) | newer task <id> | idle <n> days.
Guard: session running | PR open #<n> | PR state unknown #<n> (<why>) | unpushed work <branch> (<n> commits) |
uncommitted <worktree>.

Exit: scan 0; drop 0 when every named task dropped, else 1; archive 0 when every named task archived, else 1; revive 0
when every named task revived, else 1; 2 on a bad command line.

Writes: scan writes nothing but the store's note of a task that is gone or moved. drop and revive write only through tempo_state.py (a
subprocess: it stays the only writer of a task's state, events and the ledger); archive moves folders through
tempo_distill.archive_folder and, for the fleet worker record that names a folder it archives, calls
tempo_fleet.settle_dropped. It never deletes a task folder, a worktree or a branch.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
sys.path.insert(0, str(HERE.parents[1] / "distill" / "scripts"))
import tempo_branches  # noqa: E402
import tempo_ci  # noqa: E402
import tempo_dash  # noqa: E402
import tempo_distill  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
import tempo_ticket  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

STATE = HERE / "tempo_state.py"
CANDIDATE = ("RUNNING", "WAITING-ON-JORGE", "FAILED", "ABORTED")
ENDED = ("DONE", "FAILED", "ABORTED", "DROPPED")
BUILT_STAGES = {"BUILD", "SLICES", "REPOS", "INTEGRATE", "REVIEW", "QA", "SHIP", "CI-WAIT", "JOINT-QA"}
START_STAGES = {"BUILD", "SLICES", "REPOS"}
NOT_OWNER_FLOWS = ("QA", "INV")
REMOTE = "origin"
DAY = 86400


def call_state(args):
    """Every tempo_state.py call of this script. A test wraps it to let another writer act between two calls."""
    return subprocess.run([sys.executable, str(STATE), "--no-import", *map(str, args)], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)


def refusal(r):
    """The reason in a failed tempo_state.py call: its `REFUSED: <reason>` line, else its last error line."""
    lines = [x.strip() for x in (r.stderr or "").splitlines() if x.strip()] or \
            [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
    for x in reversed(lines):
        if x.startswith("REFUSED: "):
            return x[len("REFUSED: "):]
    return (lines[-1] if lines else f"tempo_state.py exited {r.returncode}")


def load(d):
    return tempo_state.read(d)


def place(d):
    """The task folder `d` in the checkout the store has it in, however `d` spells it: a `.tempo` that is a link does
    not lead out of that checkout."""
    tempo_state.require_import()  # while the import waits it is said so, not of this folder alone
    p, row = tempo_state._locate(d)
    return tempo_state._folder_of(row) if row else p


def checkout(d):
    return Path(d).parent.parent


def pname(d):
    return checkout(d).name


def short(s, n=160):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


# ---------- reading ----------

def pr_urls(st):
    out = []
    if isinstance(st.get("pr"), str) and st["pr"].strip():
        out.append(st["pr"].strip())
    for e in st.get("prs") or []:
        if isinstance(e, dict) and isinstance(e.get("url"), str) and e["url"].strip() and e["url"].strip() not in out:
            out.append(e["url"].strip())
    return out


def reached_build(st):
    stages = {st.get("stage"), *[e[-3] for e in st.get("log") or [] if isinstance(e, list) and len(e) >= 3]}
    return bool(stages & (BUILT_STAGES - START_STAGES))


def last_write(d):
    """Seconds since the epoch of the last activity of task folder d, as distill's idle rule counts it."""
    return tempo_distill.newest_write(Path(d))


def live_folders():
    """Folders listed by a live Claude session other than the caller's own (the set tempo_dash.owned() reads)."""
    out = set()
    found = tempo_state.sessions()
    if not found:
        return out
    table = tempo_procs.snapshot()
    me = tempo_procs.find_owner(table)
    for s in found:
        if s["pid"] == me or not tempo_procs.is_claude(s["pid"], table):
            continue
        try:
            out |= {str(Path(x).resolve()) for x in s["dirs"]}
        except (OSError, ValueError):
            continue
    return out


def task_ids(repo, seen):
    """The ids of the checkout's tasks, also of those whose state cannot be read: what keeps their worktrees theirs.
    `seen`: the checkouts this command has read already."""
    if repo not in seen:
        bad = []
        seen[repo] = {p.name for p, _ in tempo_state.tasks(repo, unreadable=bad) + bad}
    return seen[repo]


def ticket_line(repo, tid):
    """(key, closed, detail, why): from `ticket-state`. why is set when the state could not be read."""
    try:
        out = tempo_procs.cfg(repo, "ticket-state", tid)
    except Exception as e:  # a failed or slow call is UNVERIFIED, never an error
        err = getattr(e, "stderr", None) or str(e)
        return None, False, None, short(err or type(e).__name__)
    line = next((x for x in out.splitlines() if x.startswith("TICKET-STATE:")), "")
    w = line.split(None, 3)[1:]
    if not w or w[0] == "NONE":
        return None, False, None, None
    if w[0] == "UNKNOWN":
        return (w[1] if len(w) > 1 else None), False, None, short(w[2] if len(w) > 2 else "unknown")
    if len(w) > 1 and w[1] in ("CLOSED", "OPEN"):
        return w[0], w[1] == "CLOSED", (w[2] if len(w) > 2 else w[1]), None
    return None, False, None, short(line or "no TICKET-STATE line")


class Scan:
    """One reading of the machine: the tasks, the PR states, the tickets and git, for the tasks in `only` (all when None)."""

    def __init__(self, roots, days, offline, only=None, registered=True):
        self.days, self.offline, self.warns, self.tix = days, offline, [], {}
        self.ids = {}  # checkout -> task_ids
        self.pruned = tempo_procs.prune_registry() if registered else []
        self.bad = []
        self.tasks = {t["dir"]: t for t in tempo_dash.tasks(roots, 0, lite=True, unreadable=self.bad, registered=registered)}
        self.live = live_folders()
        self.fetched = {}
        self.rows = []
        cands = [t for t in self.tasks.values() if self.candidate(t) and (only is None or t["dir"] in only)]
        self.units = []  # (task, [child entries]) for each candidate
        for t in sorted(cands, key=lambda x: x["dir"]):
            self.units.append((t, self.children(t)))
        self.prefetch()
        for t, kids in self.units:
            self.rows.append(self.row(t, kids, only is not None))

    @staticmethod
    def candidate(t):
        st = t["state"]
        return st.get("status") in CANDIDATE and not st.get("parent")

    def children(self, t):
        out = []
        for key, c in (t["state"].get("children") or {}).items():
            if not isinstance(c, dict) or not c.get("folder"):
                continue
            k = self.tasks.get(str(Path(c["folder"]).resolve()))
            if k and k["state"].get("status") != "DONE":
                out.append((key, k, bool(c.get("dropped"))))
        return out

    def prefetch(self):
        """One gh round for every PR and one ticket read per id, a few at a time."""
        items = [x for t, kids in self.units for x in [t, *[k for _, k, _ in kids]]]
        if self.offline:
            self.prs, self.tix = {}, {}
            return
        targets = [(str(checkout(Path(x["dir"]))), u) for x in items for u in pr_urls(x["state"])]
        self.prs = tempo_ci.snapshot(targets)["prs"] if targets else {}
        # the key of every other top-level task of those checkouts too: the newer task may be DONE, or no candidate
        repos = {str(checkout(Path(x["dir"]))) for x in items}
        others = [t for t in self.tasks.values() if not t["state"].get("parent") and str(checkout(Path(t["dir"]))) in repos]
        ids = list(dict.fromkeys((str(checkout(Path(x["dir"]))), x["task"]) for x in [*items, *others]))
        with ThreadPoolExecutor(max_workers=4) as pool:
            got = list(pool.map(lambda a: ticket_line(*a), ids))
        self.tix = dict(zip(ids, got))

    def fetch(self, repo):
        """One git fetch per checkout; a failed one is one WARN line and git reads the last fetch."""
        if repo in self.fetched or self.offline:
            return
        self.fetched[repo] = True
        if not tempo_branches.ok(repo, "remote", "get-url", REMOTE):
            return
        # followRemoteHEAD=never: a fetch writes no refs/remotes/<remote>/HEAD the repo did not have
        r = tempo_branches.git(repo, "-c", f"remote.{REMOTE}.followRemoteHEAD=never", "fetch", "--prune", REMOTE, check=False)
        if r.returncode:
            why = (r.stderr.strip().splitlines() or ["?"])[-1]
            self.warns.append(f"WARN fetch {repo}: {short(why)}")

    # ----- one task -----

    def evidence(self, x, kid, unv, newer=True):
        """(evidence, guards) of task entry x; unverified (what, why) pairs go to unv."""
        d, st = Path(x["dir"]), x["state"]
        repo = checkout(d)
        ev, gd = [], []
        # PRs
        urls = pr_urls(st)
        main = st["pr"].strip() if isinstance(st.get("pr"), str) and st["pr"].strip() else (urls[0] if urls else None)
        states, bad = {}, False
        for u in urls:
            n = tempo_dash.pr_no(u)
            e = self.prs.get(u) if not self.offline else {"error": "offline"}
            if not e or e.get("error"):
                why = (e or {}).get("error") or "not read"
                unv.append((f"{kid}pr #{n}", short(why)))
                gd.append(f"PR state unknown #{n} ({short(why)})")
                bad = True
            else:
                states[u] = e.get("state")
        for u, s in states.items():
            if s not in ("MERGED", "CLOSED"):
                gd.append(f"PR open #{tempo_dash.pr_no(u)}")
        if urls and not bad and all(s in ("MERGED", "CLOSED") for s in states.values()):
            merged = "MERGED" in states.values()
            pick = main if main in states and (states[main] == "MERGED") == merged else next(u for u, s in states.items() if (s == "MERGED") == merged)
            ev.append(f"pr {'merged' if merged else 'closed'} #{tempo_dash.pr_no(pick)}")
        # branch
        b = st.get("task_branch")
        if b and st.get("flow") not in NOT_OWNER_FLOWS:
            try:
                self.branch(x, repo, st, b, bool(urls), ev, gd, unv, kid)
            except (RuntimeError, OSError) as e:
                unv.append((f"{kid}git {b}", short(str(e))))
        # ticket
        tid = x["task"]
        key, closed, detail, why = (None, False, None, "offline") if self.offline else self.tix.get((str(repo), tid), (None, False, None, None))
        if why:
            unv.append((f"{kid}ticket{' ' + key if key else ''}", why))
        elif closed:
            ev.append(f"ticket closed {key} ({detail})")
        if key and newer and not kid:
            n = self.newer(x, repo, key)
            if n:
                ev.append(f"newer task {n}")
        # idle
        # alive is read as the guard reads it, without the caller's own session: a `show` or a `resume` run in this
        # session registers the folder with it, and that is no sign that anyone else is working in the folder
        if self.days > 0 and str(d.resolve()) not in self.live:
            n = int((time.time() - last_write(d)) // DAY)
            if n >= self.days:
                ev.append(f"idle {n} days")
        # a live session is a guard; the caller's own is left out
        if str(d.resolve()) in self.live:
            gd.append("session running")
        return ev, gd

    def branch(self, x, repo, st, b, has_pr, ev, gd, unv, kid):
        if not tempo_branches.ok(repo, "rev-parse", "--git-dir"):
            return
        self.fetch(repo)
        local = tempo_branches.sha(repo, f"refs/heads/{b}")
        remote = tempo_branches.sha(repo, f"refs/remotes/{REMOTE}/{b}")
        if local is None and not tempo_branches.on_remote(repo, b):
            if has_pr or reached_build(st):
                ev.append(f"branch gone {b}")
            return
        tip = local or remote
        base = st.get("base_commit")
        if not tip or not base or tip == base:
            return
        own = tempo_branches.out(repo, "rev-list", "--count", f"{base}..{tip}")
        if not own.isdigit() or int(own) == 0:
            return
        ref = tempo_branches.base_ref(repo, REMOTE, st.get("base_branch"))
        why, reason = tempo_branches.in_base(repo, tip, ref, tempo_branches.git_version(repo) >= tempo_branches.MERGE_TREE_MIN)
        if why:
            ev.append(f"work in base {b} ({why})")
        elif reason and "cannot run" in reason:
            unv.append((f"{kid}work in base {b}", short(reason)))
        if local and why is None:
            n = tempo_branches.out(repo, "rev-list", "--count", local, "--not", "--remotes")
            if n.isdigit() and int(n) > 0:
                gd.append(f"unpushed work {b} ({n} commits)")

    def worktree_guards(self, x):
        d = Path(x["dir"])
        repo = checkout(d)
        if not tempo_branches.ok(repo, "rev-parse", "--git-dir"):
            return []
        ids = task_ids(repo, self.ids) | {d.name}
        out = []
        for w in tempo_branches.worktrees(repo):
            if tempo_branches.owner(Path(w["path"]).name, ids) == d.name and tempo_branches.worktree_status(w["path"]).stdout.strip():
                out.append(f"uncommitted {w['path']}")
        return out

    def newer(self, x, repo, key):
        """The id of a task on the same ticket that started after this one, or None."""
        d, mine = Path(x["dir"]), x["state"].get("started") or ""
        best = None
        for o in self.tasks.values():
            od = Path(o["dir"])
            if od == d or checkout(od) != repo or o["state"].get("flow") in NOT_OWNER_FLOWS or o["state"].get("parent"):
                continue
            okey = self.tix.get((str(repo), o["task"]), (None,))[0]
            st = o["state"].get("started") or ""
            if okey == key and st > mine and (best is None or st > best[0]):
                best = (st, o["task"])
        if best:
            return best[1]
        if tempo_ticket.KEY_OK.match(key) and key not in (".", ".."):
            led = tempo_ticket.load(repo / ".tempo", key)
            ids = [t["task"] for t in (led or {}).get("tasks", [])]
            if d.name in ids and ids.index(d.name) + 1 < len(ids):
                return ids[ids.index(d.name) + 1]
        return None

    def row(self, t, kids, named):
        d = Path(t["dir"])
        st = t["state"]
        unv = []
        ev, gd = self.evidence(t, "", unv)
        kev = []
        for key, k, plan_dropped in kids:
            kunv = []
            e, g = self.evidence(k, "", kunv, newer=False)
            ended = k["state"].get("status") in ENDED
            kev.append({"key": key, "dir": k["dir"], "task": k["task"], "status": k["state"].get("status"),
                        "state": k["state"], "ended": ended, "counts": not ended and not plan_dropped,
                        "evidence": e, "guards": g, "unv": kunv, "x": k})
            unv += [(f"child {key} {w}", why) for w, why in kunv]
        has = bool(ev) or any(k["evidence"] for k in kev if k["counts"])
        if has or named:
            for x in [{"x": t, "g": gd, "kid": ""}, *[{"x": k["x"], "g": k["guards"], "kid": k["key"]} for k in kev]]:
                x["g"].extend(self.worktree_guards(x["x"]))
        all_ev = ev + [f"child {k['key']}: {e}" for k in kev if k["counts"] for e in k["evidence"]]
        all_gd = gd + [f"child {k['key']}: {g}" for k in kev for g in k["guards"]]
        return {"dir": d, "id": d.name, "project": checkout(d), "status": st.get("status"), "stage": st.get("stage"),
                "evidence": all_ev, "guards": all_gd, "own_guards": gd, "children": kev, "unverified": unv, "state": st}


# ---------- scan ----------

def print_scan(s):
    for p in s.pruned:
        print(f"PRUNED: {p}")
    for w in s.warns:
        print(w)
    for u in s.bad:
        if u["why"].startswith("NOT IMPORTED: "):
            print(u["why"])
    by = {}
    for r in s.rows:
        by.setdefault(r["project"], []).append(r)
    stale = guarded = 0
    for proj in sorted(by, key=str):
        listed = [r for r in by[proj] if r["evidence"]]
        ns = [r for r in listed if not r["guards"]]
        ng = [r for r in listed if r["guards"]]
        unv = [r for r in by[proj] if r["unverified"]]
        if not listed and not unv:
            continue
        print(f"PROJECT: {proj} ({len(ns)} stale, {len(ng)} guarded)")
        for r in sorted(ns, key=lambda r: r["id"]):
            print(f"STALE {proj.name}/{r['id']} {r['status']}/{r['stage']} | {'; '.join(r['evidence'])}")
        for r in sorted(ng, key=lambda r: r["id"]):
            print(f"GUARDED {proj.name}/{r['id']} {r['status']}/{r['stage']} | {'; '.join(r['evidence'])} | guard: {'; '.join(r['guards'])}")
        for r in sorted(unv, key=lambda r: r["id"]):
            for what, why in r["unverified"]:
                print(f"UNVERIFIED {proj.name}/{r['id']} {what}: {why}")
        stale += len(ns)
        guarded += len(ng)
    print(f"TOTAL: {stale} stale, {guarded} guarded, {len(s.tasks)} read, {len(s.pruned)} pruned")


def cmd_scan(a):
    print_scan(Scan([str(Path(r).resolve()) for r in a.root], a.days, a.offline))
    return 0


# ---------- drop ----------

def cmd_drop(a):
    named = [(Path(x).resolve(), False) for x in a.task] + [(Path(x).resolve(), True) for x in a.guarded]
    if not named:
        print("tempo_stale: drop needs --task DIR or --guarded DIR", file=sys.stderr)
        return 2
    seen, names = set(), []
    for d, g in named:
        if d not in seen:
            seen.add(d)
            names.append((d, g))
    only = {str(d) for d, _ in names}
    for d, _ in names:
        load(d)  # a folder that is not imported ends the command before anything changes
    s = Scan(sorted({str(checkout(d)) for d, _ in names}), a.days, a.offline, only=only, registered=False)
    rows = {str(r["dir"]): r for r in s.rows}
    refused = []
    for d, guarded in names:
        r, t = rows.get(str(d)), s.tasks.get(str(d))
        pre = f"{pname(d)}/{d.name}"
        if r is None:
            if t is None:
                refused.append(f"REFUSED {pre}: not a task")
            elif t["state"].get("parent"):
                refused.append(f"REFUSED {pre}: child of {Path(t['state']['parent']).name}")
            else:
                refused.append(f"REFUSED {pre}: status {t['state'].get('status')}")
        elif r["guards"] and not guarded:
            refused.append(f"REFUSED {pre}: guard: {'; '.join(r['guards'])}")
        elif not r["evidence"] and not (a.why or "").strip():
            refused.append(f"REFUSED {pre}: no evidence")
    if refused:
        print("\n".join(refused))
        print("Nothing was changed.")
        return 1
    rc = 0
    for d, guarded in names:
        r = rows[str(d)]
        pre = f"{r['project'].name}/{r['id']}"
        why = (a.why or "").strip() or "; ".join(r["evidence"])
        by = "jorge" if (a.why or "").strip() else "sweep"

        def args(dir_, status, evidence, guards, kids):
            out = ["drop", dir_, "--why", why, "--by", by, "--expect", status]
            for e in evidence:
                out += ["--evidence", e]
            for g in guards if guarded else []:
                out += ["--guard", g]
            for k in kids:
                out += ["--child", k]
            return out

        res = call_state(args(str(d), r["status"], r["evidence"], r["guards"], [k["dir"] for k in r["children"] if not k["ended"]]))
        if res.returncode:
            print(f"REFUSED {pre}: {refusal(res)}")
            rc = 1
            continue
        print(f"DROPPED {pre}: {why}")
        for k in (k for k in r["children"] if not k["ended"]):
            kres = call_state(args(k["dir"], k["status"], k["evidence"], k["guards"], []))
            if kres.returncode:
                print(f"REFUSED {pre}/{Path(k['dir']).name}: {refusal(kres)}")
                now = (load(k["dir"]) or {}).get("status") or "unreadable"
                print(f"PARTIAL {pre}: child {Path(k['dir']).name} still {now}")
                rc = 1
    return rc


# ---------- archive ----------

def staged_docs(d, st, offline):
    """The reason `d` holds staged docs that were never applied, else None."""
    pending = []
    for sub in ("docs", "docs-package"):
        p = d / sub
        try:
            applied = not json.loads((p / "applied.json").read_text(encoding="utf-8")).get("skipped")
        except (OSError, ValueError, AttributeError):
            applied = (p / "applied.json").exists()
        if p.is_dir() and not applied and any(f.is_file() and f.name != "applied.json" for f in p.rglob("*")):
            pending.append(sub)
    if not pending:
        return None
    url = st.get("pr") if isinstance(st.get("pr"), str) and st["pr"].strip() else None
    if not url:
        return None
    n = tempo_dash.pr_no(url)
    e = {"error": "offline"} if offline else tempo_ci.snapshot([(str(checkout(d)), url)])["prs"].get(url) or {"error": "not read"}
    if e.get("error"):
        return f"PR state unknown #{n}"
    if e.get("state") == "CLOSED":
        return None
    return f"staged docs not applied (PR #{n} {'merged' if e.get('state') == 'MERGED' else 'open'})"


def folder_problem(d, st, offline, own=True, seen=None):
    """Why folder d cannot be archived yet (steps of /tempo:stale archive), or None."""
    if own and st.get("status") != "DROPPED":
        return f"status {st.get('status')}"
    if tempo_state.archived(d):
        return "it is in the archive already"
    repo = checkout(d)
    why = tempo_distill.unmovable(repo, d)
    if why:
        return why
    ids = task_ids(repo, {} if seen is None else seen) | {d.name}
    for w in tempo_distill.linked_worktrees(repo):
        if tempo_branches.owner(w.name, ids) == d.name:
            return f"worktree still there {w}"
    return None


def child_folders(st):
    for c in (st.get("children") or {}).values():
        if isinstance(c, dict) and c.get("folder") and Path(c["folder"]).exists() \
                and not tempo_state.archived(c["folder"]):
            yield place(c["folder"])


def fleet_block(d, st):
    """Settle the fleet worker record that names folder d; `fleet worker <K> <STATUS>` when one is still not ended."""
    import tempo_fleet
    import tempo_os
    try:
        keys = [st["fleet"]] if isinstance(st.get("fleet"), str) and st["fleet"] else []
        for rec in tempo_fleet.records(unreadable=[]):  # one of `keys` that cannot be read raises below
            try:
                if rec.get("task_dir") and Path(rec["task_dir"]).resolve() == d.resolve() and rec.get("key") not in keys:
                    keys.append(rec["key"])
            except (OSError, KeyError, TypeError):
                continue
        for k in keys:
            rec = tempo_fleet.load(k)
            if rec is None or rec.get("status") in tempo_fleet.ENDED:
                continue
            rec = tempo_fleet.settle_dropped(rec)
            if rec.get("status") not in tempo_fleet.ENDED:
                return f"fleet worker {k} {rec.get('status')}"
        return None
    except tempo_os.Unreadable as e:  # not known to be ended: the folder stays
        return f"fleet worker record unreadable: {e}"


def child_pr_block(kids, offline):
    """`child <id> PR open #<n>` or `child <id> PR state unknown #<n>` for the first ended child (not DONE) whose PR is open or unread."""
    todo = [(kd, ks, u) for kd, ks in kids if ks.get("status") != "DONE" for u in pr_urls(ks)]
    if not todo:
        return None
    snap = {} if offline else tempo_ci.snapshot([(str(checkout(kd)), u) for kd, _, u in todo])["prs"]
    for kd, _, u in todo:
        e = {"error": "offline"} if offline else snap.get(u) or {"error": "not read"}
        if e.get("error"):
            return f"child {kd.name} PR state unknown #{tempo_dash.pr_no(u)}"
        if e.get("state") not in ("MERGED", "CLOSED"):
            return f"child {kd.name} PR open #{tempo_dash.pr_no(u)}"
    return None


def archive_one(d, offline, seen=None):
    """(ok, printed) for one named folder: its checks, then the move of its children and itself."""
    st = load(d)
    pre = f"{pname(d)}/{d.name}"
    if st is None:
        print(f"NOT-ARCHIVED {pre}: no readable task state")
        return False
    seen = {} if seen is None else seen
    why = folder_problem(d, st, offline, seen=seen)
    kids = []
    if why is None:
        for kd in child_folders(st):
            ks = load(kd) or {}
            if ks.get("status") not in ENDED:
                why = f"child {kd.name} {ks.get('status')}"
                break
            kids.append((kd, ks))
    if why is None:
        why = staged_docs(d, st, offline)
    for kd, ks in kids if why is None else []:
        w = folder_problem(kd, ks, offline, own=False, seen=seen) or staged_docs(kd, ks, offline)
        if w:
            why = f"child {kd.name} {w}"
            break
    if why is None:
        why = child_pr_block(kids, offline)
    if why:
        print(f"NOT-ARCHIVED {pre}: {why}")
        return False
    for f, fs, label in [(kd, ks, f"{pre}/{kd.name}") for kd, ks in kids] + [(d, st, pre)]:
        w = fleet_block(f, fs)
        if w:
            print(f"NOT-ARCHIVED {label}: {w}")
            return False
    for f, label in [(kd, f"{pre}/{kd.name}") for kd, _ in kids] + [(d, pre)]:
        try:
            dest = tempo_distill.archive_folder(checkout(f), f)
        except (OSError, tempo_distill.shutil.Error):
            return False  # archive_folder printed FAILED; a parent whose child did not move stays
        print(f"ARCHIVED {label} -> {dest}")
    return True


def cmd_archive(a):
    tempo_state.require_import("tasks", "fleet")  # before anything is listed, archived or moved
    seen = {}
    named = list(dict.fromkeys(place(x) for x in a.task))
    for d in named:
        load(d)  # a folder that is not imported ends the command before anything changes
    ok = [archive_one(d, a.offline, seen) for d in named]
    return 0 if all(ok) else 1


# ---------- revive ----------

def cmd_revive(a):
    rc = 0
    named = list(dict.fromkeys(place(x) for x in a.task))
    for d in named:
        st = load(d) or {}  # a folder that is not imported ends the command before anything changes
        if st.get("status") == "DROPPED":
            for k in (st.get("dropped") or {}).get("children") or []:
                load(place(k))
    for d in named:
        st = load(d)
        pre = f"{pname(d)}/{d.name}"
        if st is None or st.get("status") != "DROPPED":
            print(f"REFUSED {pre}: status {(st or {}).get('status') or 'unreadable'}")
            rc = 1
            continue
        kids = [place(k) for k in (st.get("dropped") or {}).get("children") or []]
        res = call_state(["set", d, "--status", "RUNNING"])
        if res.returncode:
            print(f"REFUSED {pre}: {refusal(res)}")
            rc = 1
            continue
        print(f"REVIVED {pre}")
        for k in kids:
            if (load(k) or {}).get("status") != "DROPPED":
                continue
            r = call_state(["set", k, "--status", "RUNNING"])
            if r.returncode:
                print(f"REFUSED {pre}/{k.name}: {refusal(r)}")
                rc = 1
            else:
                print(f"REVIVED {pname(k)}/{k.name}")
    return rc


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_stale.py", description="TEMPO stale tasks")
    sp = p.add_subparsers(dest="cmd", required=True)
    sc = sp.add_parser("scan")
    sc.add_argument("--root", action="append", default=[])
    sc.add_argument("--days", type=int, default=14)
    sc.add_argument("--offline", action="store_true")
    dr = sp.add_parser("drop")
    dr.add_argument("--task", action="append", default=[])
    dr.add_argument("--guarded", action="append", default=[])
    dr.add_argument("--why")
    dr.add_argument("--days", type=int, default=14)
    dr.add_argument("--offline", action="store_true")
    ar = sp.add_parser("archive")
    ar.add_argument("--task", action="append", required=True)
    ar.add_argument("--offline", action="store_true")
    rv = sp.add_parser("revive")
    rv.add_argument("--task", action="append", required=True)
    a = p.parse_args(argv)
    run = {"scan": cmd_scan, "drop": cmd_drop, "archive": cmd_archive, "revive": cmd_revive}[a.cmd]
    return tempo_state.not_imported_exit(lambda: run(a))


if __name__ == "__main__":
    sys.exit(main())
