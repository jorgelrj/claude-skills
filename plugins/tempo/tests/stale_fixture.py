#!/usr/bin/env python3
"""A fake machine for checking stale-task handling: one task folder per evidence, guard and refusal case.

    python3 plugins/tempo/tests/stale_fixture.py <dir>

builds, under the fresh folder <dir>:
  repo/         a git repo on main (first commit: a .gitignore holding `.tempo/`), pushed to remote.git, with
                .tempo/config.yaml (one github tracker, ticket_pattern "(?:#|/issues/)(\\d+)") and the tasks below
  remote.git/   the bare remote ("origin")
  cache/        TEMPO_CACHE: the registry (cache/tasks/<tag>.json) and the live session file (cache/sessions/<pid>.json)
  bin/gh        a gh stub that answers from gh.json (below); bin/ holds nothing else, so a run can put it first on PATH
  gh.json       {"pr": {"<n>": {number, url, state, headRefName, headRefOid, baseRefName, isDraft, mergeStateStatus,
                reviewDecision}}, "issue": {"<n>": {"state"}}}; issue 7 is CLOSED
  live/claude   a script that sleeps 3600 s, started detached so it counts as a running `claude` session
  live.pid      its pid
  gone/         the folder of a registered task (gone/.tempo/T-1) that is deleted after it is registered

and prints the three lines to `eval`:
    export TEMPO_CACHE=<dir>/cache
    export PATH=<dir>/bin:$PATH
    export TEMPO_NOTIFY=0

Tasks under repo/.tempo/ (fresh = files written now; idle = every file and `started` 20 days back), and what a
scan at 14 days is expected to say:
  T-wait     WAITING-ON-JORGE SPEC     waiting esc-1.md, wait_seq 1, follow-up F-1 OPEN, fresh      not listed
  T-run      RUNNING BUILD             .claim naming a dead pid, fresh                              not listed
  T-done     DONE DONE                 fresh                                                        not listed
  T-aborted  ABORTED BUILD             fresh, no branch, no PR                                      not listed
  T-merged   WAITING-ON-JORGE CI-WAIT  PR 11 MERGED; feat/t-merged (one own commit, merged --no-ff
                                       into main, both pushed); clean worktree .tempo/worktrees/T-merged
                                                                    STALE pr merged #11; work in base feat/t-merged (merged)
  T-closed   ABORTED REVIEW            PR 12 CLOSED; feat/t-closed exists nowhere                   STALE pr closed #12; branch gone feat/t-closed
  T-old      FAILED BUILD              no branch, no PR, idle                                       STALE idle 20 days
  T-open     ABORTED CI-WAIT           PR 13 OPEN, idle                                             GUARDED idle 20 days; guard PR open #13
  T-local    ABORTED BUILD             feat/t-local with one unpushed commit, idle                  GUARDED idle 20 days; guard unpushed work feat/t-local (1 commits)
  T-dirty    ABORTED BUILD             worktree .tempo/worktrees/T-dirty on tempo/T-dirty-wo-01 holding one
                                       untracked file, idle                                         GUARDED idle 20 days; guard uncommitted <worktree>
  T-live     RUNNING BUILD             PR 14 MERGED; listed in cache/sessions/<live pid>.json       GUARDED pr merged #14; guard session running
  T-ws       WAITING-ON-JORGE REPOS    child "api" = .tempo/T-ws-api, fresh                         STALE child api: idle 20 days
  T-ws-api   RUNNING BUILD             parent T-ws, idle                                            no row of its own
  7          ABORTED BUILD             started 2 days back, files fresh                             STALE ticket closed 7 (CLOSED); newer task 7-2
  7-2        WAITING-ON-JORGE SPEC     started now, fresh                                           STALE ticket closed 7 (CLOSED)
  T-new      WAITING-ON-JORGE SPEC     task_branch feat/t-new that does not exist, no PR, fresh     not listed
  T-start    RUNNING BUILD             .claim naming a dead pid; feat/t-start at the base commit    not listed
  T-docs     ABORTED CI-WAIT           PR 15 MERGED; one staged doc of the local home
                                       .tempo/docs/guide.md (docs/ without applied.json), fresh     STALE pr merged #15
Every task has base_branch main and base_commit the first commit; every PR url is https://github.com/fx/repo/pull/<n>.

gh stub: `gh pr view <n|url> --json F`, `gh pr list --head B --state all --json F`, `gh pr checks` (prints []) and
`gh issue view <n> --json state`, printing only the fields F names; an unknown PR or issue exits 1. With
GH_STUB_FAIL=1 every call exits 1 with a message on stderr.

The live stub outlives this process: `stop(<dir>)` or `kill $(cat <dir>/live.pid)` ends it.

From Python: `build(root) -> dict` with repo, cache, env, tasks (id -> folder), gone, live_pid, base_commit.
"""
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
DOCS = Path(__file__).resolve().parents[1] / "skills" / "docs" / "scripts" / "tempo_docs.py"
sys.path.insert(0, str(SCRIPTS))
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

IDLE_DAYS = 20
PATTERN = r"(?:#|/issues/)(\\d+)"  # as written inside the YAML double quotes
GH = '''#!/usr/bin/env python3
"""gh stub of the stale fixture: answers from ../gh.json."""
import json
import re
import sys
from pathlib import Path

args = sys.argv[1:]
data = json.loads((Path(__file__).resolve().parent.parent / "gh.json").read_text())
if __import__("os").environ.get("GH_STUB_FAIL"):
    sys.exit(print("gh: stub failure (GH_STUB_FAIL=1)", file=sys.stderr) or 1)


def fail(msg):
    print(f"gh: {msg}", file=sys.stderr)
    sys.exit(1)


def opt(name):
    return args[args.index(name) + 1] if name in args else None


def pick(entry, fields):
    return {k: entry.get(k) for k in (fields or "").split(",") if k}


def number(ref):
    m = re.search(r"(\\d+)/?$", ref or "")
    return m.group(1) if m else None


kind, verb = args[0:1], args[1:2]
fields = opt("--json")
if kind == ["pr"] and verb == ["view"]:
    e = data.get("pr", {}).get(number(args[2] if len(args) > 2 else ""))
    print(json.dumps(pick(e, fields))) if e else fail("no pull request found")
elif kind == ["pr"] and verb == ["list"]:
    head = opt("--head")
    print(json.dumps([pick(e, fields) for e in data.get("pr", {}).values() if e.get("headRefName") == head]))
elif kind == ["pr"] and verb == ["checks"]:
    print("[]")
elif kind == ["issue"] and verb == ["view"]:
    e = data.get("issue", {}).get(number(args[2] if len(args) > 2 else ""))
    print(json.dumps(pick(e, fields))) if e else fail("no issue found")
else:
    fail(f"stub does not answer: {' '.join(args)}")
'''
LIVE = '''#!/usr/bin/env python3
import time
time.sleep(3600)
'''
_live = {}  # pid -> Popen, so stop() reaps what this process started


def git(cwd, *a, check=True):
    r = subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(a)}: {r.stderr.strip()}")
    return r.stdout.strip()


def stamp(days_back=0):
    return (dt.datetime.now().astimezone() - dt.timedelta(days=days_back)).strftime("%Y-%m-%d %H:%M")


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def build(root):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    repo, cache, bin_ = root / "repo", root / "cache", root / "bin"
    tempo = repo / ".tempo"
    # git: bare remote, repo on main
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(root / "remote.git")], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "fixture"), ("user.email", "fixture@example.com"), ("commit.gpgsign", "false")):
        git(repo, "config", k, v)
    (repo / ".gitignore").write_text(".tempo/\n", encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "remote", "add", "origin", str(root / "remote.git"))
    git(repo, "push", "-q", "-u", "origin", "main")
    tempo.mkdir()
    (tempo / "config.yaml").write_text(
        f'version: 1\ntask:\n  trackers:\n    - type: github\n      ticket_pattern: "{PATTERN}"\n', encoding="utf-8")

    def commit_on(branch, msg, push=False):
        git(repo, "switch", "-q", "-c", branch, base)
        (repo / f"{branch.split('/')[-1]}.txt").write_text(msg, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", msg)
        if push:
            git(repo, "push", "-q", "-u", "origin", branch)
        git(repo, "switch", "-q", "main")

    git(repo, "branch", "feat/t-start", base)
    commit_on("feat/t-local", "work of t-local")
    commit_on("feat/t-merged", "work of t-merged", push=True)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feat/t-merged", "feat/t-merged")
    git(repo, "push", "-q", "origin", "main")
    (tempo / "worktrees").mkdir()
    git(repo, "worktree", "add", "-q", str(tempo / "worktrees" / "T-merged"), "feat/t-merged")
    git(repo, "worktree", "add", "-q", "-b", "tempo/T-dirty-wo-01", str(tempo / "worktrees" / "T-dirty"), "main")
    (tempo / "worktrees" / "T-dirty" / "scratch.txt").write_text("not committed\n", encoding="utf-8")

    # gh stub
    def pr(n, state, branch):
        return {"number": n, "url": f"https://github.com/fx/repo/pull/{n}", "state": state, "headRefName": branch,
                "headRefOid": f"{n:040d}", "baseRefName": "main", "isDraft": False,
                "mergeStateStatus": "CLEAN" if state == "OPEN" else "UNKNOWN", "reviewDecision": None}

    bin_.mkdir()
    (bin_ / "gh").write_text(GH, encoding="utf-8")
    (bin_ / "gh").chmod(0o755)
    prs = {11: ("MERGED", "feat/t-merged"), 12: ("CLOSED", "feat/t-closed"), 13: ("OPEN", "feat/t-open"),
           14: ("MERGED", "feat/t-live"), 15: ("MERGED", "feat/t-docs")}
    (root / "gh.json").write_text(json.dumps({"pr": {str(n): pr(n, *v) for n, v in prs.items()},
                                              "issue": {"7": {"state": "CLOSED"}}}, indent=2) + "\n", encoding="utf-8")

    # tasks
    folders = {}

    def make(tid, status, stage, pr_n=None, branch=None, idle=False, started=None, **extra):
        d = tempo / tid
        d.mkdir()
        folders[tid] = d
        s = tempo_state.new_state(tid, "FULL", f"fixture {tid}", "main", base, task_branch=branch)
        s["status"], s["stage"] = status, stage
        s["started"] = s["stage_since"] = started or stamp(IDLE_DAYS if idle else 0)
        if pr_n:
            url = f"https://github.com/fx/repo/pull/{pr_n}"
            s["pr"] = url
            s["prs"] = [{**tempo_state.pr_entry(url, base="main", state=prs[pr_n][0]), "main": True}]
        s.update(extra)
        tempo_state.save(d, s)
        return d

    claim = lambda d: (d / ".claim").write_text(json.dumps({"claimed": stamp(), "pid": 1, "owner": dead_pid()}) + "\n",
                                                encoding="utf-8")
    d = make("T-wait", "WAITING-ON-JORGE", "SPEC", waiting="esc-1.md", wait_seq=1, wait_kind="question",
             waiting_since=stamp(), followups=[{"id": "F-1", "text": "follow-up of the fixture", "after": [], "status": "OPEN"}])
    (d / "esc-1.md").write_text("# Escalation 1\nA question for Jorge.\n", encoding="utf-8")
    claim(make("T-run", "RUNNING", "BUILD"))
    make("T-done", "DONE", "DONE")
    make("T-aborted", "ABORTED", "BUILD")
    make("T-merged", "WAITING-ON-JORGE", "CI-WAIT", pr_n=11, branch="feat/t-merged")
    make("T-closed", "ABORTED", "REVIEW", pr_n=12, branch="feat/t-closed")
    make("T-old", "FAILED", "BUILD", idle=True)
    make("T-open", "ABORTED", "CI-WAIT", pr_n=13, idle=True)
    make("T-local", "ABORTED", "BUILD", branch="feat/t-local", idle=True)
    make("T-dirty", "ABORTED", "BUILD", idle=True)
    live = make("T-live", "RUNNING", "BUILD", pr_n=14)
    make("T-ws", "WAITING-ON-JORGE", "REPOS",
         children={"api": {"folder": str(tempo / "T-ws-api"), "stage": None, "status": None, "pr": None}})
    make("T-ws-api", "RUNNING", "BUILD", idle=True, parent=str(tempo / "T-ws"))
    make("7", "ABORTED", "BUILD", started=stamp(2))
    make("7-2", "WAITING-ON-JORGE", "SPEC")
    make("T-new", "WAITING-ON-JORGE", "SPEC", branch="feat/t-new")
    claim(make("T-start", "RUNNING", "BUILD", branch="feat/t-start"))
    make("T-docs", "ABORTED", "CI-WAIT", pr_n=15)

    # a staged doc of the local home
    home = tempo / "docs"
    (home / "adr").mkdir(parents=True)
    (home / "guide.md").write_text("# Guide\n\nHow the fixture works.\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(DOCS), "stage", "--task-dir", str(folders["T-docs"]), "--repo", str(repo),
                        "--home", str(home), "--adr", str(home / "adr"), "--doc", "guide.md"], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"tempo_docs stage: {(r.stderr or r.stdout).strip()}")
    staged = folders["T-docs"] / "docs" / "new" / "guide.md"
    staged.write_text(staged.read_text(encoding="utf-8") + "\nA line the task added.\n", encoding="utf-8")

    # idle: every file of the folder 20 days back
    old = time.time() - IDLE_DAYS * 86400
    for tid in ("T-old", "T-open", "T-local", "T-dirty", "T-ws-api"):
        for f in folders[tid].rglob("*"):
            if f.is_file():
                os.utime(f, (old, old))
        state_seed.set_written(folders[tid], old, events=True)

    # registry, written by path: this process may import tempo_procs under another TEMPO_CACHE
    def register(d):
        (cache / "tasks").mkdir(parents=True, exist_ok=True)
        (cache / "tasks" / f"{tempo_procs.tag(d)}.json").write_text(json.dumps({"dir": str(d), "task": d.name}), encoding="utf-8")

    for d in folders.values():
        register(d)
    gone = root / "gone" / ".tempo" / "T-1"
    gone.mkdir(parents=True)
    g = tempo_state.new_state("T-1", "FULL", "gone", "main", base)
    tempo_state.save(gone, g)
    register(gone)
    subprocess.run(["rm", "-rf", str(root / "gone")], check=True)

    # the live session
    (root / "live").mkdir()
    (root / "live" / "claude").write_text(LIVE, encoding="utf-8")
    p = subprocess.Popen([sys.executable, str(root / "live" / "claude")], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _live[p.pid] = p
    (root / "live.pid").write_text(str(p.pid), encoding="utf-8")
    state_seed.seed_session(p.pid, [live], cache=cache)
    for _ in range(100):  # until ps lists it as a claude process
        if tempo_procs.is_claude(p.pid, tempo_procs.snapshot()):
            break
        time.sleep(0.05)

    return {"repo": repo, "cache": cache, "base_commit": base, "tasks": folders, "gone": gone, "live_pid": p.pid,
            "env": {"TEMPO_CACHE": str(cache), "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "TEMPO_NOTIFY": "0"}}


def stop(root):
    """Kill the live stub named in <root>/live.pid."""
    try:
        pid = int((Path(root) / "live.pid").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    proc = _live.pop(pid, None)
    if proc:
        proc.wait()


def main(argv):
    if len(argv) != 1:
        sys.exit("usage: stale_fixture.py <dir>")
    root = Path(argv[0]).resolve()
    if root.exists() and any(root.iterdir()):
        sys.exit(f"stale_fixture: {root} is not empty; give a fresh folder")
    build(root)
    print(f"export TEMPO_CACHE={root}/cache")
    print(f"export PATH={root}/bin:$PATH")
    print("export TEMPO_NOTIFY=0")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
