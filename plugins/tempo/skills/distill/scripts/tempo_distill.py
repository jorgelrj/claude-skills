#!/usr/bin/env python3
"""TEMPO distill: carry session rules forward in .tempo/rules.md and clear finished session folders.

Standard library only, plus `gh` to read a PR's state and, for a DROPPED folder a fleet worker names,
`tempo_fleet.py status <K>` as a subprocess. Only this script writes .tempo/rules.md
and only it deletes or archives a session folder.

Usage: tempo_distill.py <command> --repo R [args]
  list     [--abandoned-after D] [--json]
                                         every task folder under R/.tempo:
                                         ELIGIBLE <id> <reason> | SOURCES: <files to read for rules>
                                           | SAVED: <git-ignored files, an edited .env say, whose only copy is here>
                                           | CORRECTIONS: <what reviewers, CI and QA sent back: findings-ext-*,
                                             findings-ci-*, ci/round-*, ci/reviews.md, qa-r*/qa-joint-r* that FAIL>
                                           | LEARNED: <one lesson>  (<report it came from>), one per line, from
                                             the ## Learned sections of report-*, integration*, qa-r*, qa-joint-r*
                                         ABANDONED <id> <reason> | SOURCES: ...   (only with D above 0)
                                         KEPT <id> <reason>
                                         then TOTAL: <n> eligible, <n> abandoned, <n> kept
  apply    --task ID ... [--abandoned ID ... --abandoned-after D] (--delete | --archive)
                                         checks every task again and refuses the whole call (exit 1, nothing
                                         changes) when a --task is not ELIGIBLE, or an --abandoned is KEPT
                                         (--abandoned needs --archive: it is never deleted);
                                         NOT-ARCHIVED <id>: fleet worker <K> <STATUS> (exit 1, that folder and its
                                         record stay, the others go on) for a DROPPED task whose fleet worker
                                         is still not ended after `tempo_fleet.py status <K> --json` settled it;
                                         deletes the folders, or moves them to .tempo/archive/<id> with an
                                         .archived stamp. --delete too moves a folder with SAVED files there:
                                         ARCHIVED ... (not deleted: ...). An archived task keeps its state and events in the
                                         store, a deleted one leaves the task list. Clears the DUE mark, so
                                         `due` can suggest distill again
  archive  --days N [--delete NAME ...]  OLD <name> <age>d for each folder under .tempo/archive/ archived N
                                         or more days ago, with ` SAVED: <files>` when it holds the only copy
                                         of some, then TOTAL: <n> archived, <n> older than N days.
                                         N 0 prints ARCHIVE: PRUNING-OFF. --delete removes the named folders,
                                         and refuses the whole call when one is not OLD
  due      --threshold N [--mark]        DISTILL: DUE <n> finished sessions (exit 0) once ELIGIBLE reaches N,
                                         else DISTILL: NOT-DUE (also when N is 0, or the mark is set).
                                         --mark records that Jorge was told, so DUE prints once per pile
  rules    show                          .tempo/rules.md as numbered lines, or RULES: NONE
  rules    add --text T [--from ID]      appends one rule; DUPLICATE (exit 3) when a saved rule says the
                                         same words, TOO-LONG (exit 1) past 200 characters,
                                         FULL (exit 1) at 40 rules
  rules    edit N --text T [--from ID]   rewrites rule N in place (a correction or a sharper wording of it,
                                         never a second line beside it): EDITED N. <rule>  (was: <old>);
                                         DUPLICATE (exit 3) when another rule says the same words, TOO-LONG
                                         (exit 1); without --from it keeps the rule's old (from ...)
  rules    drop N ...                    removes the numbered rules (from `rules show`)

Eligibility. A session is ELIGIBLE only when all of these hold:
  - its stage or status is DONE (a FAILED or ABORTED task never shipped and can be resumed);
  - it has a PR, gh says MERGED and tempo_land.py finished what follows the merge (its ticket, staged docs and
    branches; a merge an older TEMPO recorded counts as finished); or it has no PR and is a child (a slice ships with its parent's PR),
    a parent whose every child folder is eligible, or PLAN-ONLY (a plan delivered). An open PR,
    a PR closed without merge, and any other DONE task with no PR are KEPT;
  - git lists no linked worktree named after it (<id> or <id>-...);
  - it is not a child whose parent is under the same .tempo and KEPT, and no child under the same
    .tempo is KEPT (a parent and its slices go together).
Abandoned. With --abandoned-after D above 0, a session that never shipped and that nothing has written
for D days is ABANDONED instead of KEPT: FAILED, ABORTED or DROPPED (reason `dropped: <why>`), its PR closed without merge, or DONE with no PR.
It still needs no linked worktree, and it goes with its parent and slices (KEPT beats ABANDONED beats
ELIGIBLE). A running task, an open PR and a PR state gh cannot read are KEPT at any age.
Everything else is KEPT with the reason. gh missing or failing keeps the task.
Exit 0 ok, 1 error or refused, 3 duplicate rule.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "orchestrator" / "scripts"))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_branches  # noqa: E402
import tempo_state  # noqa: E402

MAX_RULE = 200
MAX_RULES = 40
HEADER = ("# TEMPO rules\n"
          "Written by tempo_distill.py. Rules Jorge gave for every later task, one per line.\n"
          "The orchestrator reads this file at the start of every run. Edit it with `rules add`, `rules edit` and `rules drop`.\n\n")
SOURCE_GLOBS = ("decisions.md", "esc-*.md", "task.md", "pr.md")
# What a reviewer, CI or QA sent back: read as corrections, a pattern of which may become a rule (with Jorge's yes).
CORRECTION_GLOBS = ("findings-ext-*.md", "review/findings-ext-*.md", "findings-ci-*.md", "review/findings-ci-*.md",
                    "ci/round-*.md", "ci/reviews.md")
QA_GLOBS = ("qa-r*.md", "qa-joint-r*.md")
LEARNED_GLOBS = ("report-*.md", "integration*.md", "qa-r*.md", "qa-joint-r*.md")
RESULT_FAIL = re.compile(r"^##\s+\d+\s+Result\s*\n(?:\s*\n)*\s*FAIL\b", re.M)
MAX_LEARNED = 20
MARK = ".distill-due"
STAMP = ".archived"
DAY = 86400
FLEET_ENDED = {"DONE", "FAILED", "ABORTED", "DROPPED"}  # tempo_fleet.ENDED
FLEET = Path(__file__).resolve().parents[2] / "orchestrator" / "scripts" / "tempo_fleet.py"
RANK = {"ELIGIBLE": 0, "ABANDONED": 1, "KEPT": 2}


def unmovable(repo, d):
    """Why task folder d cannot go to the archive of `repo`, else None."""
    d = Path(d)
    if d.is_symlink():
        return f"it is a link to {os.path.realpath(d)}: put the folder itself in .tempo/ first"
    if os.path.realpath(d.parent) not in (os.path.realpath(tempo(repo)), os.path.realpath(tempo(repo) / "archive")):
        if d.parent.name not in (".tempo", "archive"):
            return "its checkout cannot be told from this path: name it as <checkout>/.tempo/<task-id>"
        return f"it is not in {tempo(repo)}: name it by its path in the checkout"
    return None


def archive_folder(repo, d):
    """Move task folder d to <repo>/.tempo/archive/<name> (-2, -3 on a clash) and stamp it .archived; the task keeps its
    row, state and events at the new folder. Returns the destination. When the move fails, `FAILED <name>: <error>` is
    printed and the exception is raised again."""
    d = Path(d)
    try:
        why = unmovable(repo, d)
        if why:
            raise OSError(why)
        dest = tempo(repo) / "archive" / d.name
        n = 2
        while dest.exists():
            dest = tempo(repo) / "archive" / f"{d.name}-{n}"
            n += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(dest))
    except (OSError, shutil.Error) as e:
        print(f"FAILED {d.name}: {e}")
        raise
    try:
        (dest / STAMP).write_text(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n",
                                  encoding="utf-8")
    except OSError as e:  # the folder is already in the archive
        print(f"FAILED {d.name}: moved to {dest} but not stamped: {e}")
        raise
    try:
        tempo_state.read(dest)  # its Marker tells the store the new place
    except tempo_state.StoreError as e:  # the folder is archived all the same
        print(f"WARN {d.name}: archived in {dest}, but the store could not record the new place yet ({e});"
              " the next list records it")
    return dest


def tempo(repo):
    return Path(repo).resolve() / ".tempo"


def load(d):
    return tempo_state.read(d)


def pr_state(repo, url):
    try:
        r = subprocess.run(["gh", "pr", "view", url, "--json", "state"], cwd=repo,
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"gh failed: {e}"
    if r.returncode:
        return None, f"gh pr view failed: {(r.stderr or r.stdout).strip().splitlines()[-1:] or ['?']}"
    try:
        return json.loads(r.stdout).get("state"), None
    except ValueError:
        return None, "gh gave no JSON"


def linked_worktrees(repo):
    """Paths of the repo's linked worktrees (git worktree list), wherever git.worktree_root puts them."""
    try:
        r = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    paths = [Path(line[9:]) for line in r.stdout.splitlines() if line.startswith("worktree ")]
    return paths[1:]  # the first is the main checkout


def newest_write(d):
    """Seconds since the epoch of the last activity of task folder d: the last write of its state, an event or a process
    row, or of a file in it. The Marker, the lock files and the folder's own time are no activity: an import writes and
    deletes files there. A folder with none of these gives its own time.
    A procs.json that held no row is no activity either: the store has no process row to carry its time."""
    try:
        written = tempo_state.touched(d, procs=True)
    except tempo_state.NotThisFolder:  # a copy of a task's folder: its files say when it was written
        written = 0.0
    times = [written] if written else []
    for root, _, files in os.walk(d):
        for f in files:
            if f == ".task" or (f.startswith(".") and f.endswith(".lock")):
                continue
            try:
                times.append((Path(root) / f).stat().st_mtime)
            except OSError:
                continue
    return max(times) if times else Path(d).stat().st_mtime


def idle_days(d):
    return int((time.time() - newest_write(d)) // DAY)


def landed(s):
    """Whether tempo_land.py finished what follows the merge. A workspace child lands with its parent. A merge that an older
    TEMPO recorded has no landing record and counts as finished."""
    if s.get("flow") in ("QA", "INV"):  # it only looked at the PR
        return True
    p = Path(s["parent"]) if s.get("parent") else None
    try:
        up = load(p) if p and p.is_dir() else None
    except tempo_state.StoreError:
        return False
    if up and up.get("status") != "DROPPED" and (up.get("landing") or {}).get("done"):
        return True
    here = s.get("landing")
    return bool(here.get("done")) if here else all(e.get("state") in ("MERGED", "CLOSED") for e in s.get("prs") or [])


def saved(d):
    """The git-ignored files that `tempo_branches.py finish` copied out of the task's worktrees: the only copies."""
    root = Path(d) / tempo_branches.SAVED
    return sorted(p.relative_to(d).as_posix() for p in root.rglob("*") if not p.is_dir() or p.is_symlink())


def own_verdict(repo, d, s, worktrees, abandon_days=0, depth=0):
    """(verdict, reason) from the task's own state, before parent and child links.
    verdict is ELIGIBLE, ABANDONED or KEPT."""
    if s is None:
        return "KEPT", "its state cannot be read"
    stage, status = s.get("stage"), s.get("status")
    unshipped = None  # the reason, when the task ended without shipping
    if status == "DROPPED":
        why = (s.get("dropped") or {}).get("why") if isinstance(s.get("dropped"), dict) else None
        unshipped = f"dropped: {why}" if why else "dropped"
    elif status in ("FAILED", "ABORTED"):
        unshipped = f"status {status}: never shipped, can be resumed"
    elif stage != "DONE" and status != "DONE":
        return "KEPT", f"running: stage {stage}, status {status}"
    left = [w for w in worktrees if w.name == d.name or w.name.startswith(d.name + "-")]
    if left:
        return "KEPT", f"worktree still there: {left[0]}"
    if unshipped is None:
        pr = s.get("pr") or next((e.get("url") for e in (s.get("prs") or []) if e.get("url")), None)  # PRs added before any `set --pr` count too
        if pr:
            state, err = pr_state(repo, pr)
            if err:
                return "KEPT", f"PR state unknown ({err})"
            if state == "MERGED":
                for e in [e for e in (s.get("prs") or []) if e.get("url") != pr]:  # the task's other PRs (orchestrator 3.12.3) ship with it
                    st2, err2 = pr_state(repo, e["url"])
                    if err2:
                        return "KEPT", f"PR state unknown ({err2})"
                    if st2 not in ("MERGED", "CLOSED"):
                        return "KEPT", f"PR still {st2 or 'unknown'}: {e['url']}"
                left = [f for f in (s.get("followups") or []) if f.get("status") == "OPEN"]
                if left:
                    return "KEPT", f"follow-up still open: {left[0].get('id')}: {left[0].get('text')}"
                if not landed(s):
                    return "KEPT", "PR merged, but not landed yet (its ticket, local docs or branches): run /tempo:cleanup"
                return "ELIGIBLE", "done, PR merged"
            if state != "CLOSED":
                return "KEPT", f"PR still {state or 'unknown'}: {pr}"
            unshipped = f"PR closed without merge: never shipped: {pr}"
        elif s.get("parent"):
            return "ELIGIBLE", "done, ships with its parent"
        elif s.get("children") and depth < 3:
            worst = ("ELIGIBLE", "done, every child shipped")
            for name, ch in s["children"].items():
                cd = Path(ch.get("folder") or "")
                if ch.get("dropped") or not ch.get("folder") or not cd.is_dir() or tempo_state.archived(cd):
                    continue  # a child dropped from the plan (orchestrator 6.6.9) never ships; an archived one is put away
                crepo = cd.parent.parent
                try:
                    v, why = own_verdict(crepo, cd, load(cd), linked_worktrees(crepo), abandon_days, depth + 1)
                except tempo_state.NotImported as e:
                    v, why = "KEPT", f"NOT IMPORTED: {e}"
                except tempo_state.StoreError as e:
                    v, why = "KEPT", f"its state cannot be read: {e}"
                if RANK[v] > RANK[worst[0]]:
                    worst = (v, f"child {name} is {v.lower()}: {why}")
            return worst
        elif s.get("mode") == "PLAN-ONLY":
            return "ELIGIBLE", "done, plan delivered"
        else:
            unshipped = "done but no PR: never shipped"
    idle = idle_days(d)
    if abandon_days > 0 and idle >= abandon_days:
        return "ABANDONED", f"{unshipped}; idle {idle} days"
    return "KEPT", unshipped


def cannot_be_read(folder):
    """Whether a folder that is there has a state the store cannot give: then nothing says it has ended."""
    if not folder.is_dir():
        return False
    try:
        tempo_state.read(folder)
    except tempo_state.StoreError:
        return True
    return False


def sessions(repo, abandon_days=0, skipped=None):
    """[(id, dir, verdict, reason)] for every task folder under .tempo, sorted by id.
    verdict is ELIGIBLE, ABANDONED (only when abandon_days is above 0) or KEPT. A folder whose old files the store does
    not know is KEPT for its parent and slices and is no row: `skipped`, a dict, gets {name: NotImported}."""
    root = tempo(repo)
    if not root.is_dir():
        return []
    unread = []
    found = tempo_state.tasks(root.parent, unreadable=unread)
    hidden = {d.name: e for d, e in unread if isinstance(e, tempo_state.NotImported)}
    if skipped is not None:
        skipped.update(hidden)
    states = {d.name: s for d, s in found} | {d.name: None for d, _ in unread}
    dirs = sorted(d for d, _ in found + unread)
    wts = linked_worktrees(repo)
    verdict = {d.name: own_verdict(repo, d, states[d.name], wts, abandon_days) for d in dirs}
    links = set()  # (child, parent), both names of `verdict`

    def known(folder):
        """The name `folder` of this .tempo has in the groups, None for one that is no part of them."""
        if folder.resolve().parent != root.resolve():
            return None
        if folder.name not in verdict and cannot_be_read(folder):  # such as a copy of a task's folder
            verdict[folder.name], hidden[folder.name] = ("KEPT", "its state cannot be read"), None
        return folder.name if folder.name in verdict else None

    for d in dirs:
        s = states[d.name]
        if s is None:  # its own links cannot be read: a slice is named after its parent
            slice_of = re.fullmatch(r"(.+)-s\d+", d.name)
            if slice_of and known(root / slice_of.group(1)):
                links.add((d.name, slice_of.group(1)))
            continue
        p = s.get("parent")
        if p:
            pp = Path(p) if Path(p).is_absolute() else Path(repo).resolve() / p
            name = known(pp)
            if name:
                links.add((d.name, name))
            elif pp.resolve().parent != root.resolve() and cannot_be_read(pp):  # a workspace's, in another .tempo
                verdict[d.name] = ("KEPT", f"parent {pp.name} is kept: its state cannot be read")
        for ch in (s.get("children") or {}).values():
            if ch.get("dropped") or not ch.get("folder"):
                continue
            name = known(Path(ch["folder"]))
            if name and states.get(name) is None:
                links.add((name, d.name))
    changed = True
    while changed:  # a parent and its slices take the worst verdict of the group: KEPT, then ABANDONED
        changed = False
        for child, parent in sorted(links):
            for a, b, who in ((child, parent, f"parent {parent}"), (parent, child, f"child {child}")):
                v = verdict[b][0]
                if RANK[verdict[a][0]] < RANK[v]:
                    verdict[a] = (v, f"{who} is {v.lower()}")
                    changed = True
    return [(d.name, d, *verdict[d.name]) for d in dirs if d.name not in hidden]


def sources(d):
    found = []
    for g in SOURCE_GLOBS:
        found += sorted(p.name for p in d.glob(g))
    return list(dict.fromkeys(found))


def read(p):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def corrections(d):
    """Files where a reviewer, CI or QA corrected the work: external and CI findings, CI rounds, and QA rounds that FAIL."""
    found = []
    for g in CORRECTION_GLOBS:
        found += sorted(p.relative_to(d).as_posix() for p in d.glob(g) if p.is_file())
    for g in QA_GLOBS:
        found += sorted(p.name for p in d.glob(g) if p.is_file() and RESULT_FAIL.search(read(p)))
    return list(dict.fromkeys(found))


def learned(d):
    """[(lesson, file)] from the `## Learned` sections of the session's reports, NIL lines and repeats left out."""
    out, seen = [], set()
    files = sorted({p for g in LEARNED_GLOBS for p in d.glob(g) if p.is_file()}, key=lambda p: p.name)
    for p in files:
        inside = False
        for line in read(p).splitlines():
            if line.startswith("## "):
                inside = bool(re.match(r"^##\s+Learned\s*$", line, re.I))
                continue
            text = line[2:].strip() if inside and line.startswith("- ") else ""
            if text and not re.match(r"^(nil|none|n/a)\.?$", text, re.I) and norm(text) not in seen:
                seen.add(norm(text))
                out.append((text, p.name))
    return out[:MAX_LEARNED]


def cmd_list(repo, abandon_days, as_json):
    skipped = {}
    rows = sessions(repo, abandon_days, skipped)
    if as_json:
        for e in skipped.values():  # beside the list, which is a JSON array
            print(f"NOT IMPORTED: {e}", file=sys.stderr)
        print(json.dumps([{"id": i, "verdict": v, "eligible": v == "ELIGIBLE", "reason": why,
                           "sources": sources(d) if v != "KEPT" else [],
                           "saved": saved(d) if v != "KEPT" else [],
                           "corrections": corrections(d) if v != "KEPT" else [],
                           "learned": [{"text": t, "file": f} for t, f in learned(d)] if v != "KEPT" else []}
                          for i, d, v, why in rows], indent=2))
        return 0
    for kind in ("ELIGIBLE", "ABANDONED", "KEPT"):
        for i, d, v, why in rows:
            if v == kind:
                print(f"{v} {i} {why}")
                if v != "KEPT":
                    print(f"  SOURCES: {' '.join(str(d / f) for f in sources(d)) or 'NIL'}")
                    if saved(d):
                        print(f"  SAVED: {' '.join(str(d / f) for f in saved(d))}")
                    fixes = corrections(d)
                    if fixes:
                        print(f"  CORRECTIONS: {' '.join(str(d / f) for f in fixes)}")
                    for text, f in learned(d):
                        print(f"  LEARNED: {text}  ({f})")
    for e in skipped.values():
        print(f"NOT IMPORTED: {e}")
    n = {k: sum(1 for r in rows if r[2] == k) for k in RANK}
    print(f"TOTAL: {n['ELIGIBLE']} eligible, {n['ABANDONED']} abandoned, {n['KEPT']} kept")
    return 0


def fleet_block(d, s):
    """Settle the fleet worker record that names folder d through `tempo_fleet.py status <K> --json`;
    `fleet worker <K> <STATUS>` when one is still not ended. Never writes a fleet record itself."""
    keys = [s["fleet"]] if isinstance(s.get("fleet"), str) and s["fleet"] else []
    d = Path(d).resolve()
    unread = []
    found = tempo_state.records("fleet", unreadable=unread)
    there = {*found, *(k for k, _ in unread)}
    for rec in found.values():
        try:
            if rec.get("task_dir") and Path(rec["task_dir"]).resolve() == d and rec["key"] not in keys:
                keys.append(rec["key"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue

    def status(k):
        bad = []
        got = tempo_state.records("fleet", k, unreadable=bad)
        if any(key == k for key, _ in bad):  # not known to be ended: the folder stays
            return "UNREADABLE"
        return (got.get(k) or {}).get("status")
    for k in keys:
        if not isinstance(k, str) or k not in there or status(k) in FLEET_ENDED:
            continue
        try:
            subprocess.run([sys.executable, str(FLEET), "status", k, "--json"], capture_output=True, text=True,
                           timeout=120, stdin=subprocess.DEVNULL,
                           # --repo may be another project's; this script never starts the import
                           env={**os.environ, "TEMPO_FLEET_SCOPE": "all", "TEMPO_NO_IMPORT": "1"})
        except (OSError, subprocess.TimeoutExpired):
            pass
        after = status(k)
        if after not in FLEET_ENDED:
            return f"fleet worker {k} {after}"
    return None


def cmd_apply(repo, tasks, abandoned, abandon_days, archive):
    if archive or any(saved(tempo(repo) / t) for t in tasks if "/" not in t):  # before anything is listed, archived or moved
        tempo_state.require_import("tasks", "fleet")
    if abandoned and (abandon_days <= 0 or not archive):
        print("REFUSED: --abandoned needs --abandoned-after D above 0 (distill.abandoned_after_days) and --archive:"
              " an abandoned session can still be resumed, so it is archived, never deleted")
        print("Nothing was changed.")
        return 1
    skipped = {}
    rows = {i: (d, v, why) for i, d, v, why in sessions(repo, abandon_days if abandoned else 0, skipped)}
    for t in [*tasks, *abandoned]:
        if t in skipped:
            raise skipped[t]
    bad = []
    for t, allowed in [(t, ("ELIGIBLE",)) for t in tasks] + [(t, ("ELIGIBLE", "ABANDONED")) for t in abandoned]:
        if t not in rows:
            bad.append(f"REFUSED {t}: no such session")
        elif rows[t][1] not in allowed:
            why = rows[t][2] + (" (abandoned: pass it with --abandoned)" if rows[t][1] == "ABANDONED" else "")
            bad.append(f"REFUSED {t}: {why}")
    if bad:
        print("\n".join(bad))
        print("Nothing was changed.")
        return 1
    root = tempo(repo)
    failed = False
    for t in dict.fromkeys(tasks + abandoned):
        d = rows[t][0]
        only = saved(d)
        if archive or only:
            st = load(d) or {}
            if st.get("status") == "DROPPED":
                why = fleet_block(d, st)
                if why:
                    print(f"NOT-ARCHIVED {t}: {why}")
                    failed = True
                    continue
            try:
                dest = archive_folder(repo, d)
            except (OSError, shutil.Error):
                failed = True  # archive_folder printed the FAILED line
                continue
            print(f"ARCHIVED {t} -> {dest}" + (f" (not deleted: it holds the only copy of {', '.join(only)})" if only and not archive else ""))
        else:
            shutil.rmtree(d)
            tempo_state.prune(d)  # so that no scan reports it as gone
            print(f"DELETED {t}")
    (root / MARK).unlink(missing_ok=True)
    return 1 if failed else 0


def cmd_due(repo, threshold, mark):
    root = tempo(repo)
    if mark:
        root.mkdir(parents=True, exist_ok=True)
        (root / MARK).write_text("suggested\n", encoding="utf-8")
        print("DISTILL: MARKED")
        return 0
    n = sum(1 for r in sessions(repo) if r[2] == "ELIGIBLE") if threshold > 0 and not (root / MARK).exists() else 0
    print(f"DISTILL: DUE {n} finished sessions" if threshold > 0 and n >= threshold else "DISTILL: NOT-DUE")
    return 0


def archived_at(d):
    """When folder d moved to the archive: its .archived stamp, else its last write (archived before 0.33.0)."""
    try:
        text = (d / STAMP).read_text(encoding="utf-8").strip()
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (OSError, ValueError):
        return newest_write(d)


def old_archives(repo, days, skipped):
    """([(name, age in days)] older than days, how many archived folders there are). One whose age is in old files the
    store does not know goes to `skipped`, {name: NotImported}."""
    root = tempo(repo) / "archive"
    dirs = sorted(e for e in root.iterdir() if e.is_dir()) if root.is_dir() else []
    ages = []
    for d in dirs:
        try:
            tempo_state.require_no_old(d)
            ages.append((d.name, int((time.time() - archived_at(d)) // DAY)))
        except tempo_state.NotImported as e:
            skipped[d.name] = e
    return [(n, a) for n, a in ages if a >= days], len(dirs)


def cmd_archive(repo, days, delete):
    # an archived folder with old files is neither listed nor deleted before the import
    tempo_state.require_import("tasks", "fleet")
    if days <= 0:
        print("ARCHIVE: PRUNING-OFF (distill.archive_days is 0)")
        if delete:
            print("REFUSED: nothing is deleted while pruning is off")
            return 1
        return 0
    skipped = {}
    old, total = old_archives(repo, days, skipped)
    if delete:
        for n in delete:
            if n in skipped:
                raise skipped[n]
        names, bad = dict(old), []
        for n in delete:
            if n not in names:  # only plain folder names under archive/ are ever in `old`
                where = tempo(repo) / "archive" / n
                plain = "/" not in n and n not in (".", "..")
                why = "not in .tempo/archive" if not plain or not where.is_dir() else f"archived under {days} days ago"
                bad.append(f"REFUSED {n}: {why}")
        if bad:
            print("\n".join(bad))
            print("Nothing was changed.")
            return 1
        for n in dict.fromkeys(delete):
            shutil.rmtree(tempo(repo) / "archive" / n)
            print(f"DELETED archive/{n}")
        return 0
    for n, a in old:
        only = saved(tempo(repo) / "archive" / n)
        print(f"OLD {n} {a}d" + (f" SAVED: {' '.join(only)}" if only else ""))
    for e in skipped.values():
        print(f"NOT IMPORTED: {e}")
    print(f"TOTAL: {total} archived, {len(old)} older than {days} days")
    return 0


RULE = re.compile(r"^- (.+?)(?:  \(from [^)]*\))?$")


def norm(text):
    return re.sub(r"[^\w]+", " ", text.casefold()).strip()


def read_rules(path):
    if not path.exists():
        return []
    return [m.group(0) for line in path.read_text(encoding="utf-8").splitlines() if (m := RULE.match(line))]


def write_rules(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + "".join(line + "\n" for line in lines), encoding="utf-8")


def cmd_rules(repo, a):
    path = tempo(repo) / "rules.md"
    lines = read_rules(path)
    if a.action == "show":
        print("\n".join(f"{n}. {line[2:]}" for n, line in enumerate(lines, 1)) or "RULES: NONE")
        return 0
    if a.action == "add":
        text = " ".join(a.text.split()).lstrip("- ")
        if not text:
            print("EMPTY: give the rule text")
            return 1
        if len(text) > MAX_RULE:
            print(f"TOO-LONG: {len(text)} characters, at most {MAX_RULE}. Say it in one short sentence.")
            return 1
        for n, line in enumerate(lines, 1):
            if norm(RULE.match(line).group(1)) == norm(text):
                print(f"DUPLICATE: rule {n} already says it: {line[2:]}")
                return 3
        if len(lines) >= MAX_RULES:
            print(f"FULL: {MAX_RULES} rules saved. Drop or merge one first (`rules drop N`).")
            return 1
        line = f"- {text}" + (f"  (from {a.source})" if a.source else "")
        write_rules(path, lines + [line])
        print(f"ADDED {len(lines) + 1}. {line[2:]}")
        return 0
    if a.action == "edit":
        if a.number < 1 or a.number > len(lines):
            print(f"NO-SUCH-RULE: give a number from 1 to {len(lines)}" if lines else "NO-SUCH-RULE: no rules saved")
            return 1
        text = " ".join(a.text.split()).lstrip("- ")
        if not text:
            print("EMPTY: give the rule text")
            return 1
        if len(text) > MAX_RULE:
            print(f"TOO-LONG: {len(text)} characters, at most {MAX_RULE}. Say it in one short sentence.")
            return 1
        for n, line in enumerate(lines, 1):
            if n != a.number and norm(RULE.match(line).group(1)) == norm(text):
                print(f"DUPLICATE: rule {n} already says it: {line[2:]}. Drop rule {a.number} instead.")
                return 3
        old = lines[a.number - 1]
        src = re.search(r"  \(from ([^)]*)\)$", old)
        source = a.source or (src.group(1) if src else None)
        lines[a.number - 1] = f"- {text}" + (f"  (from {source})" if source else "")
        write_rules(path, lines)
        print(f"EDITED {a.number}. {lines[a.number - 1][2:]}  (was: {old[2:]})")
        return 0
    drop = set(a.numbers)
    if not drop or any(n < 1 or n > len(lines) for n in drop):
        print(f"NO-SUCH-RULE: give numbers from 1 to {len(lines)}")
        return 1
    write_rules(path, [line for n, line in enumerate(lines, 1) if n not in drop])
    for n in sorted(drop):
        print(f"DROPPED {n}. {lines[n - 1][2:]}")
    return 0


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--json", action="store_true")
    ls.add_argument("--abandoned-after", type=int, default=0, metavar="DAYS")
    ap = sub.add_parser("apply")
    ap.add_argument("--task", action="append", default=[])
    ap.add_argument("--abandoned", action="append", default=[], metavar="ID")
    ap.add_argument("--abandoned-after", type=int, default=0, metavar="DAYS")
    how = ap.add_mutually_exclusive_group(required=True)
    how.add_argument("--delete", action="store_true")
    how.add_argument("--archive", action="store_true")
    ar = sub.add_parser("archive")
    ar.add_argument("--days", type=int, required=True)
    ar.add_argument("--delete", nargs="+", default=[], metavar="NAME")
    du = sub.add_parser("due")
    du.add_argument("--threshold", type=int, default=0)
    du.add_argument("--mark", action="store_true")
    ru = sub.add_parser("rules")
    rs = ru.add_subparsers(dest="action", required=True)
    rs.add_parser("show")
    ra = rs.add_parser("add")
    ra.add_argument("--text", required=True)
    ra.add_argument("--from", dest="source")
    re_ = rs.add_parser("edit")
    re_.add_argument("number", type=int)
    re_.add_argument("--text", required=True)
    re_.add_argument("--from", dest="source")
    rd = rs.add_parser("drop")
    rd.add_argument("numbers", type=int, nargs="+")
    for sp in (ls, ap, ar, du, ru):
        sp.add_argument("--repo", default=".")
    for sp in (rs.choices.values()):
        sp.add_argument("--repo", default=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if a.cmd == "list":
        return cmd_list(a.repo, a.abandoned_after, a.json)
    if a.cmd == "apply":
        if not a.task and not a.abandoned:
            p.error("apply needs --task or --abandoned")
        return cmd_apply(a.repo, a.task, a.abandoned, a.abandoned_after, a.archive)
    if a.cmd == "archive":
        return cmd_archive(a.repo, a.days, a.delete)
    if a.cmd == "due":
        return cmd_due(a.repo, a.threshold, a.mark)
    return cmd_rules(a.repo, a)


if __name__ == "__main__":
    sys.exit(main())
