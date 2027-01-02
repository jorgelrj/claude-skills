#!/usr/bin/env python3
"""TEMPO processes: start, track and tear down what a task runs, and sweep for leftovers.

A dev server, emulator, simulator, watcher or container that an agent starts with
nohup, `&` or setsid outlives the agent and the session. On 2026-10-30 a headless
Android emulator (8.3 GB, 17 h), five Java services (3 GB) and two `nest --watch`
processes (1.9 GB, 42 h) pushed a Mac to 11 GB of swap. This script makes every
process TEMPO starts findable, and stops exactly those, never anything else.

How a process is marked. Every process `start` and tempo_run.py launch carries
three environment variables, which every child inherits, even one a helper script
starts with nohup or that re-parents to launchd:
  TEMPO_TAG    12 hex digits naming the task folder (see `tag`); the registry in
               ~/.cache/tempo/tasks/<tag>.json maps it back to the folder
  TEMPO_OWNER  PID of the Claude Code process the task runs in (0 when unknown)
  TEMPO_SVC    the label, for processes `start` launched (long-lived services)
  TEMPO_RUN    the run ID, for processes tempo_run.py launched (finite commands)
Each `start` also writes an entry in <task>/procs.json (the ledger): PID, process
group, start time, command, log and an optional --stop command (for things that run
outside the process tree, such as a docker compose stack). The environment is read
from /proc on Linux and `ps -E` on macOS; where it cannot be read, the ledger's
process groups still find what `start` launched. Native Windows exposes no other
process's environment and has no process groups: there a PowerShell process table
gives each ledger PID and its descendants, the children a ledger process spawned before
it exited (a `bash -c` wrapper whose pnpm and node live on: Windows keeps the dead
parent's PID in ParentProcessId; only children created within ORPHAN_WINDOW_S of it
count, since the PID can be reused; a later child is found by the tree `start`, `adopt`,
`list` and teardown write into the ledger row while the wrapper lives), and, for a full teardown, every process whose command
line or executable names one of the task's worktrees or a `--worker` of one of its runs,
unless Explorer launched it (an IDE or terminal Jorge opened there). Editors, IDEs,
terminals and Claude Code are never stopped, nor anything below them.
taskkill /T stops each tree. A Job Object per task would not do it alone: its name dies
with the wrapper that holds the last handle, the moment the orphans need finding.

Teardown runs the ledger's stop commands in reverse start order, so a compose stack
stops before the Docker engine it runs on.

Usage: tempo_procs.py <command> [args]
  start    --task DIR --label L [--stop CMD] [--ready REGEX] [--max S] [--cwd D] -- COMMAND [ARG ...]
           Launch a long-lived process in its own session, record it, return at once. One COMMAND
           argument runs through bash -c. --ready waits up to --max seconds (default 100) for
           REGEX in its log. Prints STARTED|READY|EXITED with PID and LOG. On Windows it writes the
           service's process tree into the ledger once ready (or at once); without --ready only a later
           list, adopt, start or teardown refreshes it, so run `list` once the service is up. A --stop that would stop a
           stack or device machine-wide (`docker compose down` without -p, `adb emu kill` without -s) is
           refused (start and adopt): another task or Jorge may be using it.
  adopt    --task DIR --label L [--pid PID] [--stop CMD]
           Record something started another way: a PID (its process group too) or a stop command.
  list     --task DIR                      the ledger and every live process marked with the task
  profile  --task DIR                      make a browser profile folder for one check of the task and print its path
                                           (under ~/.cache/tempo/profiles/<tag>/); a full teardown deletes it
  stop     --task DIR [--label L]          stop the task's services (all, or one label)
  teardown --task DIR [--services-only] [--dry-run]
           Run the ledger's stop commands (last started first), then stop every live process of
           the task (--services-only: only those `start` launched, so finite runs in flight finish).
           Prints STOPPED per process, RAN per stop command, EXITED for a ledger entry with nothing
           left, FAILED for a process that would not stop, and (Windows) UNSURE for a live process that
           still names an exited entry's PID as parent but that no rule could tie to it (not stopped).
           Children of a workspace task or split task (the children its state names) are torn down too.
           A full teardown (no --services-only) then deletes the folders `profile` made for the task: DELETED
           (--dry-run: WOULD DELETE) per folder; KEPT, with why, for a symlink, a folder a live process names or works in, or
           when the processes cannot be listed; FAILED for one that could not be deleted. It deletes nothing else.
  sweep    [--kill] [--kill-pid PID ...] [--min-age MIN] [--all-users]
           Machine-wide. LEFTOVER: marked processes whose session ended, or whose task is DONE,
           FAILED, ABORTED or DROPPED, or whose folder is gone (services also when the task waits on
           Jorge). IN USE: marked processes of a running task. SUSPECT: unmarked orphans
           (parent PID 1) that look like dev tooling (emulator, java -jar, watchers, dev
           servers, flutter, chromedriver, `tail -f /dev/null`) or whose folder is a .tempo
           worktree or was deleted, older than --min-age (default 30). DEAD-SESSION: an
           orphaned Claude Code process with no tty and a revoked (Linux: deleted) terminal
           on stdin and stdout, older than --min-age; not on Windows. --kill stops LEFTOVER only. A
           SUSPECT or DEAD-SESSION is stopped only by naming its PID with --kill-pid (a dead
           session's children go with it).
  preflight [--repo DIR]                   the sweep before a campaign or fleet launches, as fleet.preflight says:
                                           off, list (default) or stop-leftovers (--kill). Below 20 GB free on the volume of --repo it also
           prints one LOW DISK line, in every mode; it only warns.
  session-end                              SessionEnd hook: stop what this session's tasks started
  reap     PID [PID ...]                   (internal) SIGTERM, wait, then SIGKILL
  owner                                    print the Claude Code PID this shell runs under
  tag      DIR                             print the task's tag
Exit 0 ok, 1 something could not be stopped or deleted, 2 usage error.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # run as a command: the `import tempo_procs` of tempo_state means this module
    sys.modules.setdefault("tempo_procs", sys.modules[__name__])
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    if sys.argv[1:2] in (["session-end"], ["reap-job"], ["reap"], ["owner"], ["tag"]):
        # these end processes or need no store, so they go on without a fixed Python; a session's end never searches
        tempo_python.switch(search=False, required=False)
    else:
        tempo_python.switch(required=not tempo_python.helps())
import tempo_os  # noqa: E402

HOME_CACHE = Path(os.environ.get("TEMPO_CACHE") or Path.home() / ".cache" / "tempo")
CONFIG = Path(__file__).resolve().parents[2] / "config" / "scripts" / "tempo_config.py"
ENDED = {"DONE", "FAILED", "ABORTED", "DROPPED"}
TAG_RE = re.compile(r"\bTEMPO_TAG=([0-9a-f]{12})\b")
OWNER_RE = re.compile(r"\bTEMPO_OWNER=(\d+)\b")
SVC_RE = re.compile(r"\bTEMPO_SVC=(\S+)")
RUN_RE = re.compile(r"\bTEMPO_RUN=(\S+)")
# tempo_fleet.py's marks on a worker's session: the adjacent pair worker_argv writes (Windows quotes the name), and
# the environment
FLEET_ARGV_RE = re.compile(r'--session-id "?[0-9a-fA-F-]+"? --name "?tempo-fleet ([A-Za-z0-9][A-Za-z0-9._-]*)')
FLEET_RE = re.compile(r"\bTEMPO_FLEET=(\S+)")
CLAUDE_EXE = re.compile(r'(^"?|[/\\])claude(\.exe)?"?$|claude-code|@anthropic-ai[/\\]claude')
# Unmarked orphans that look like dev tooling a session started for testing.
SUSPECT_RE = re.compile(
    r"qemu-system|/emulator(\s|$)|emulator\s+-avd|\bjava\b.*\s-jar\s|spring-boot|bootRun|"
    r"--watch\b|\bnodemon\b|\bvite\b|next(-server|\s+dev)|nest\s+start|webpack(-dev-server|\s+serve)|tsx\s+watch|"
    r"ts-node-dev|flutter_tester|\bflutter\s+(run|drive|test)|frontend_server|dart.*devtools|chromedriver|"
    r"--remote-debugging-port|--user-data-dir=/(tmp|var/folders|private)|tail\s+-f\s+/dev/null|sleep\s+infinity|\b(while|until)\b.*\bdo\s+sleep\s|"
    r"http\.server|uvicorn|gunicorn|xcrun\s+simctl|Simulator\.app|playwright|"
    r"build_runner\s+watch|melos\s+run|npm\s+(run\s+)?(dev|start|serve)|pnpm\s+(run\s+)?(dev|start)|yarn\s+(dev|start)")
# Parents an orphan is handed to: init, launchd, or a container's subreaper.
REAPER_RE = re.compile(r"^(/\S*/)?(init|launchd|tini|dumb-init|systemd)(\s|$)")
# Never suspects: shells, system and editor processes. Claude Code itself is told by is_claude, not by the word:
# a dev server under a repo's .claude/ folder is as much a suspect as any other.
# an interactive or login shell, not `bash -c <text>`: that one runs a command and can be left over like any other
NEVER_RE = re.compile(r"^(-?(ba|z|fi)?sh(?!(\s+-\S+)*?\s+-\w*c\w*\s)|login|tmux|screen)(\s|$)|/System/|/usr/libexec/|/Applications/(?!.*Simulator)|"
                      r"watchman|ssh-agent|gpg-agent|launchd|Code Helper|Cursor")


# ---------- process table ----------

# A start token on macOS is `ps lstart` text. In a fixed zone and locale, one process has one token whoever asks.
TOKEN_ENV = {"TZ": "UTC0", "LC_ALL": "C"}

def _clk():
    try:
        return os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError, AttributeError):
        return 100


def _etime(s):
    """ps etime [[dd-]hh:]mm:ss to seconds."""
    days, _, rest = s.rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


# One tab-separated line per process: pid, ppid, working set bytes, creation time in UTC ticks (0.1 us), executable
# path (empty when access is denied), command line. Win32_Process has no working directory.
WIN_PS = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | ForEach-Object { "
          "$c = if ($_.CommandLine) { $_.CommandLine -replace '\\s', ' ' } else { $_.Name }; "
          "$e = if ($_.ExecutablePath) { $_.ExecutablePath -replace '\\s', ' ' } else { '' }; "
          "$t = if ($_.CreationDate) { $_.CreationDate.ToUniversalTime().Ticks } else { 0 }; "
          "\"$($_.ProcessId)`t$($_.ParentProcessId)`t$($_.WorkingSetSize)`t$t`t$e`t$c\" }")


def win_ticks(epoch):
    """Seconds since 1970 as _parse_win's "start": 0.1 us ticks since year 1, UTC."""
    return int((epoch + 62135596800) * 10**7)


def _parse_win(text, now):
    """WIN_PS output to snapshot rows. `now` is UTC seconds since year 1.
    Windows cannot read another process's environment, so no row carries TEMPO_* marks, and it has no process
    groups, so pgid is the pid itself. Teardown finds a task's processes without them: see win_targets."""
    out = {}
    for line in text.splitlines():
        f = line.rstrip("\r").split("\t", 5)
        if len(f) < 6 or not f[0].isdigit():
            continue
        pid, ticks = int(f[0]), int(f[3] or 0)
        out[pid] = {"pid": pid, "ppid": int(f[1] or 0), "pgid": pid, "rss_kb": int(f[2] or 0) // 1024,
                    "age_s": max(0, int(now - ticks / 1e7)) if ticks else 0, "start": f[3], "uid": -1,
                    "command": f[5], "exe": f[4], "env": "", "cwd": None}
    return out


def snapshot(with_cwd=False):
    """Every readable process: pid, ppid, pgid, rss_kb, age_s, start (identity token), uid, command, env text."""
    out = {}
    if tempo_os.WINDOWS:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", WIN_PS],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        now = (dt.datetime.now(dt.timezone.utc) - dt.datetime(1, 1, 1, tzinfo=dt.timezone.utc)).total_seconds()
        out = _parse_win(r.stdout, now)
        if not out:  # PowerShell missing or blocked: an empty table would read as "nothing running"
            raise RuntimeError(f"tempo_procs: no process table from PowerShell: {r.stderr.strip()[:300]}")
        return out
    if Path("/proc/self/stat").exists():
        clk = _clk()
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            uid = -1
            try:
                stat = (p / "stat").read_text(encoding="utf-8")
                rest = stat[stat.rindex(")") + 2:].split()
                cmd = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
                try:
                    env = (p / "environ").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                except OSError:
                    env = ""
                rss = 0
                for line in (p / "status").read_text(encoding="utf-8").splitlines():
                    if line.startswith("VmRSS:"):
                        rss = int(line.split()[1])
                    elif line.startswith("Uid:"):
                        uid = int(line.split()[1])
                start = int(rest[19])
                d = {"pid": int(p.name), "ppid": int(rest[1]), "pgid": int(rest[2]), "rss_kb": rss,
                     "age_s": max(0, int(uptime - start / clk)), "start": str(start), "uid": uid,
                     "command": cmd or stat[stat.index("(") + 1:stat.rindex(")")], "env": env}
                if with_cwd:
                    try:
                        d["cwd"] = os.readlink(p / "cwd")
                    except OSError:
                        d["cwd"] = None
                out[d["pid"]] = d
            except (OSError, ValueError, IndexError):
                continue
        return out
    # macOS / BSD
    fmt = "pid=,ppid=,pgid=,rss=,uid=,etime=,lstart=,command="
    base = subprocess.run(["ps", "-axww", "-o", fmt], capture_output=True, encoding="utf-8", errors="replace").stdout
    envs = subprocess.run(["ps", "-axww", "-E", "-o", "pid=,lstart=,command="], capture_output=True,
                          encoding="utf-8", errors="replace", env={**os.environ, **TOKEN_ENV}).stdout
    env_by, start_by = {}, {}
    for line in envs.splitlines():
        f = line.split(None, 6)
        if len(f) >= 6 and f[0].isdigit():
            start_by[int(f[0])] = " ".join(f[1:6])
            env_by[int(f[0])] = f[6] if len(f) > 6 else ""
    for line in base.splitlines():
        f = line.split()
        if len(f) < 12 or not f[0].isdigit():
            continue
        pid = int(f[0])
        cmd = " ".join(f[11:])
        out[pid] = {"pid": pid, "ppid": int(f[1]), "pgid": int(f[2]), "rss_kb": int(f[3]), "uid": int(f[4]),
                    "age_s": _etime(f[5]), "start": start_by.get(pid, " ".join(f[6:11])), "command": cmd,
                    # as releases up to 0.53.1 wrote it, in the caller's zone and locale: records hold it
                    "start_local": " ".join(f[6:11]), "env": env_by.get(pid, "")}
    if with_cwd and out:
        cw = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn", "-u", str(os.getuid())],
                            capture_output=True, encoding="utf-8", errors="replace").stdout
        pid = None
        for line in cw.splitlines():
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n") and pid in out:
                out[pid]["cwd"] = line[1:]
    return out


def marks(p):
    e = p.get("env") or ""
    g = lambda r: (r.search(e).group(1) if r.search(e) else None)
    return {"tag": g(TAG_RE), "owner": int(g(OWNER_RE) or 0), "svc": g(SVC_RE), "run": g(RUN_RE)}


def alive(pid, start=None, table=None):
    if table is not None:
        p = table.get(int(pid))
        return bool(p) and (start is None or start in (p["start"], p.get("start_local")))
    return tempo_os.alive(pid)


def start_table(pids):
    """{pid: {"start": token}} of those of `pids` that run, with snapshot()'s token, for alive(). Lighter than it."""
    if tempo_os.WINDOWS:
        table = snapshot()
        return {p: table[p] for p in pids if p in table}
    out = {}
    for pid in pids:
        if Path("/proc/self/stat").exists():
            try:
                stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
                out[pid] = {"start": stat[stat.rindex(")") + 2:].split()[19]}
            except (OSError, ValueError, IndexError):
                pass
            continue
        found = []
        for env in ({**os.environ, **TOKEN_ENV}, None):
            r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, encoding="utf-8",
                               errors="replace", env=env)
            found.append(" ".join(r.stdout.split()))
        if all(found):
            out[pid] = {"start": found[0], "start_local": found[1]}
    return out


def ancestors(pid, table):
    seen = []
    while pid and pid in table and pid not in seen:
        seen.append(pid)
        pid = table[pid]["ppid"]
    return seen


def find_owner(table=None, pid=None):
    """PID of the nearest Claude Code process above `pid` (default: this process), or 0."""
    table = table or snapshot()
    for a in ancestors(pid or os.getpid(), table)[1:]:
        if is_claude(a, table):
            return a
    # The inherited mark counts only here (a detached worker): a session started under a marked process is its own owner.
    mark = os.environ.get("TEMPO_OWNER", "")
    return int(mark) if mark.isdigit() else 0


def is_claude(pid, table):
    """True when the process runs Claude Code: `claude ...`, or `node .../claude-code/cli.js ...`."""
    p = table.get(pid)
    return bool(p) and any(CLAUDE_EXE.search(w) for w in re.findall(r'"[^"]*"|\S+', p["command"])[:2])


# ---------- repo identity (#269) ----------

_REPO_IDS = {}  # path -> repo id, for this process: the watcher polls
GIT_PICKS_REPO = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")


def repo_id(path):
    """What names the repo of `path`: the git common dir of the nearest parent with `.git` (the same for every
    worktree and subfolder), else the nearest workspace root (.tempo/workspace.yaml), else the resolved path (also
    when git fails)."""
    path = str(path)
    if path not in _REPO_IDS:
        real = Path(path).expanduser().resolve()
        got = real
        for d in (real, *real.parents):
            if (d / ".git").exists():
                # no --path-format: git before 2.31 echoes the option and exits 0; a relative answer is from `d`
                try:
                    r = subprocess.run(["git", "-C", str(d), "rev-parse", "--git-common-dir"], capture_output=True,
                                       text=True, encoding="utf-8", errors="replace", timeout=10,
                                       stdin=subprocess.DEVNULL,
                                       env={k: v for k, v in os.environ.items() if k not in GIT_PICKS_REPO})
                except (OSError, subprocess.TimeoutExpired):
                    r = None
                if r and r.returncode == 0 and r.stdout.strip():
                    got = (d / r.stdout.strip()).resolve()
                break
            if (d / ".tempo" / "workspace.yaml").is_file():
                got = d
                break
        _REPO_IDS[path] = str(got)
    return _REPO_IDS[path]


def same_repo(a, b):
    """Two repo ids name one repo: equal, or the same folder on disk spelt differently (a case-insensitive disk keeps
    the case a path was typed in). Only stats, so it opens nothing of another project."""
    if a == b:
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def of_repo(record, rid):
    """Whether a fleet record counts for the repo `rid`: it names that repo, or either side names none."""
    theirs = record.get("repo_id") or (repo_id(record["repo"]) if record.get("repo") else None)
    return theirs is None or rid is None or same_repo(theirs, rid)


# ---------- the machine-wide cap (#309) ----------

def machine_file():
    """$TEMPO_MACHINE_FILE, else $XDG_CONFIG_HOME/tempo/machine.json, else ~/.config/tempo/machine.json."""
    given = os.environ.get("TEMPO_MACHINE_FILE")
    if given:
        return Path(given).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "tempo" / "machine.json"


def machine_cap():
    """`max_sessions` of the machine file, or None (no file, no key, null or 0). Anything else that is not a whole
    number of 1 or more warns on stderr and is None. Read on each call, so a change reaches running supervisors."""
    f = machine_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        n = data.get("max_sessions")
        if n is None or (type(n) is int and n >= 0):
            return n or None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError):
        pass
    print(f"WARN: {f}: max_sessions must be a whole number of 1 or more; no machine-wide cap", file=sys.stderr)
    return None


def _record_open(key):
    """Whether the fleet record `key` has not ended."""
    import tempo_state  # inside functions: it imports this module at the top
    try:
        rec = tempo_state.record("fleet", key)
    except tempo_state.StoreError:  # it cannot be read: never taken as ended, and its slot counts as taken
        return True
    except Exception:
        return False
    return rec is not None and rec.get("status") not in ENDED


def _is_worker(p):
    """Whether the session is a fleet worker whose record has not ended, whatever tasks it lists (its record counts it
    while it holds a slot, and a worker with none is not counted). The key is the command line's, else the
    environment's last (macOS shows it after the command). Windows shows no environment: the command line names the
    worker there."""
    keys = FLEET_ARGV_RE.findall(p.get("command") or "") or FLEET_RE.findall(p.get("env") or "")
    return bool(keys) and _record_open(keys[-1])


def session_tasks():
    """[[(state, folder), ...]]: the open tasks (not ended, not waiting on CI, not over 10 minutes at a question) of each
    live Claude Code session (register) that is no fleet worker's. One process listing. A session that gets its answer
    counts again, even when that passes the cap: a session you started by hand is never held."""
    import tempo_asks
    import tempo_state
    found = tempo_state.sessions()
    if not found:
        return []
    table, out = snapshot(), []
    for s in found:
        if not is_claude(s["pid"], table) or _is_worker(table[s["pid"]]):
            continue
        held = []
        for d in map(Path, s["dirs"]):
            try:
                st = tempo_state.read(d)
            except tempo_state.StoreError:  # what it is at cannot be told: it counts as open, under its folder's name
                held.append(({}, d))
                continue
            if st is None or st.get("status") in ENDED or st.get("stage") == "CI-WAIT" or tempo_asks.gave_place(st):
                continue
            held.append((st, d))
        out.append(held)
    return out


def hand_sessions(counted=(), sessions=None):
    """One name per session of session_tasks() (`sessions`: its answer, when already read) with a task the fleet count
    does not hold already: the task id of its last listed top task, else of its last listed task. `counted`: the fleet
    keys in that count; a task whose `fleet` key is one of them is counted there. A worker's task resumed by hand while
    its record holds no slot counts here."""
    names = []
    for tasks in session_tasks() if sessions is None else sessions:
        held = [(st, d) for st, d in tasks if not (st.get("fleet") and st["fleet"] in counted)]
        if held:
            st, d = ([x for x in held if not x[0].get("parent")] or held)[-1]
            names.append(str(st.get("task") or d.name))
    return names


# ---------- tags, registry, ledger ----------

def tag(task_dir):
    return hashlib.sha1(str(Path(task_dir).resolve()).encode()).hexdigest()[:12]


def register(task_dir, owner=0):
    """Map the tag back to the folder, and the owning session to its tasks. Cheap; called often."""
    import tempo_state
    tempo_state.register(task_dir, owner)


def _write(path, text):
    """Write via a temp file and rename, so a parallel reader never sees a half-written file."""
    tempo_os.replace_text(path, text)


def event(task_dir, **fields):
    """Append one line to the task's history, the dashboard's. Never raises, never creates the folder."""
    try:
        import tempo_state
        tempo_state.add_event(task_dir, **fields)
    except Exception:
        pass


def has_packages(python, env=None):
    """Whether the interpreter `python` has PyYAML and jsonschema, which tempo_config.py needs, in the environment
    `env` (None: this one)."""
    try:  # in this folder of ours: `-c` imports from the working folder first
        return subprocess.run([python, "-c", "import yaml, jsonschema"], stdin=subprocess.DEVNULL, capture_output=True,
                              env=env, cwd=os.path.dirname(os.path.abspath(__file__)), timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def config_python(env=None):
    """The words before the path of tempo_config.py in a command: uv when it is there, else the first of this
    interpreter, the one this script was first started with and `python3` on PATH that has PyYAML and jsonschema. With
    none it is this one, whose run says what it lacks. `env`: what a process of this interpreter that is started with
    that environment would take."""
    path = None if env is None else env.get("PATH", "")
    if shutil.which("uv", path=path):
        return ["uv", "run", "--quiet"]
    import tempo_python
    first = tempo_python.first if env is None else None  # a process started anew knows no earlier interpreter
    for python in (sys.executable, first, tempo_os.which("python3") if env is None else shutil.which("python3", path=path)):
        if python and has_packages(python, env):
            return [python]
    return [sys.executable]


def cfg(repo, *args):
    """Run tempo_config.py for `repo` and return what it prints. Raises when it fails or takes over 60 s."""
    how = config_python()
    return subprocess.run([*how, str(CONFIG), "--repo", str(repo), *map(str, args)], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60, check=True).stdout


LANDED_OK = "LANDED-OK"  # in a request: a person knows that its ticket merged before, and wants this work


def landed(repo, *items):
    """{label: why} of the items (`LABEL=text`) whose ticket is merged already (tempo_config.py landed), and the NOTE and
    WARN lines. One whose text says LANDED_OK is not looked at. Never raises: a check that cannot run stops no start."""
    items = [i for i in items if LANDED_OK not in i]
    if not items:
        return {}, []
    try:
        p = subprocess.run([*config_python(), str(CONFIG), "--repo", str(repo), "landed", *[f"--item={i}" for i in items]],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=CLAIM_MAX)
    except (OSError, subprocess.SubprocessError) as e:
        return {}, [f"WARN: whether the tickets are merged already was not checked: {type(e).__name__}"]
    if p.returncode not in (0, 3):
        said = (p.stderr or p.stdout).strip().splitlines() or [f"exit {p.returncode}"]
        return {}, [f"WARN: whether the tickets are merged already was not checked: {said[-1]}"]
    lines = p.stdout.splitlines()
    return dict(x[len("LANDED: "):].split(" ", 1) for x in lines if x.startswith("LANDED: ")), \
        [x for x in lines if x.startswith(("NOTE: ", "WARN: "))]


CLAIM_MAX = 90  # seconds: a session's command has two minutes


def tickets(repo, verb, record, *items, apart=(), again=""):
    """tempo_config.py `claim` or `unclaim` of a batch's tickets (#282), as the lines to show: none when no tracker
    syncs or TEMPO_CLAIM=0 (a campaign claims its own nodes, so its fleet calls do not). again: the command that
    finishes one cut short. Never raises: a tracker that is down never stops a start."""
    if verb == "claim" and os.environ.get("TEMPO_CLAIM") == "0":
        return []
    how = config_python()
    try:
        p = tempo_os.spawn([*how, str(CONFIG), "--repo", str(repo), verb, "--record", claims_name(record),
                            *[f"--item={i}" for i in items], *[f"--apart={t}" for t in apart]],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           encoding="utf-8", errors="replace")
    except OSError as e:
        return [f"WARN: {verb} of the tickets did not run: {e}"]
    try:
        out, err = p.communicate(timeout=CLAIM_MAX)
    except subprocess.TimeoutExpired:
        tempo_os.kill(p.pid, force=True, group=True)  # uv's child too: it would go on writing to the tracker
        p.communicate()
        return [f"WARN: {verb} of the tickets did not finish in {CLAIM_MAX} s" + (f"; go on with: {again}" if again else "")]
    if p.returncode:
        said = (err or out).strip().splitlines() or [f"exit {p.returncode}"]
        return [f"WARN: {verb} of the tickets failed: {said[-1]}"]
    return [x for x in out.splitlines() if x and not x.startswith("CLAIM: OFF")]


def claims_name(path):
    """The name in the store of the claims that one file held: `fleet:<KEY>.<repo hash>` for fleet/claims/<the same>.json,
    `campaign:<ID>.<repo hash>` for campaigns/<ID>/claims.<repo hash>.json."""
    p = Path(path)
    fleet = p.parent.name == "claims" and p.parent.parent.name == "fleet"
    if not fleet and p.name.startswith("claims."):
        return f"campaign:{p.parent.name}.{p.stem[len('claims.'):]}"
    return f"fleet:{p.stem}"


def _cards(record):
    """{card: (key, entry)} of the claims of a claims file's name. StoreError when they cannot be read: that is never
    read as no claims."""
    import tempo_state
    found = tempo_state.records("claims", f"{claims_name(record)}/")
    return {key.split("/", 1)[1]: (key, e) for key, e in found.items()}


def forget_claims(record, items):
    """These items are done: their tickets are no longer the claim's to hand back."""
    import tempo_state
    for key, e in _cards(record).values():
        if e.get("item") in items:
            tempo_state.forget_record("claims", key)


def claimed(record, items=None):
    """The cards still claimed, of these items only when given."""
    return sorted(card for card, (_, e) in _cards(record).items() if items is None or e.get("item") in items)


def prune_registry():
    """The task folders of this machine that are gone (deleted, or moved by distill), each given once."""
    import tempo_state
    return [str(d) for d in tempo_state.prune()]


def registry():
    """{tag: folder} of this machine's task folders, one that cannot be read or that the store does not know among
    them: it is a task all the same."""
    import tempo_state
    unread = []
    tempo_state.tasks(unreadable=unread)
    return {tag(d): str(d) for d in [*tempo_state.folders(), *(folder for folder, _ in unread)]}


# the variables that say which store a process opens: every process TEMPO starts gets the ones its starter has
STORE_ENV = ("TEMPO_CACHE", "TEMPO_MACHINE_FILE", "TEMPO_LOCK_DIR", "TEMPO_CHECKOUT_STORE", "XDG_CONFIG_HOME")


def child_env():
    """The environment of a process that belongs to no task: no TEMPO variable but those of the store."""
    return {k: v for k, v in os.environ.items() if not k.startswith("TEMPO_") or k in STORE_ENV}


def task_env(task_dir, owner=None, **extra):
    env = dict(os.environ)
    env["TEMPO_TAG"] = tag(task_dir) if task_dir else env.get("TEMPO_TAG", "")
    env["TEMPO_OWNER"] = str(find_owner() if owner is None else owner)
    for k, v in extra.items():
        env[f"TEMPO_{k.upper()}"] = str(v)
    return {k: v for k, v in env.items() if v != ""}


def load_ledger(d):
    import tempo_state
    return tempo_state.procs(d)


def save_ledger(d, rows):
    """Replace the task's process rows."""
    _change_ledger(d, lambda held: held.__setitem__(slice(None), rows))


def _change_ledger(d, fn):
    """fn(rows) edits the task's process rows in one locked step; False writes nothing."""
    import tempo_state
    return tempo_state.change_procs(d, fn)


# Stop commands that act on whatever answers to a shared name: each needs the scope that names only ours.
GLOBAL_STOPS = (
    (re.compile(r"\bdocker(-compose|\s+compose)\b.*\s(down|stop|kill|rm)\b"),
     re.compile(r"\s(-p\s*\S|--project-name\b)|\bCOMPOSE_PROJECT_NAME="), "docker compose needs -p <the project you started>"),
    (re.compile(r"\badb\b.*\semu\s+kill\b"), re.compile(r"\s-s\s+\S"), "adb emu kill needs -s <the serial you booted>"),
)


def unscoped_stop(cmd):
    """Why a --stop command would stop more than this task started, or None."""
    for hit, scope, why in GLOBAL_STOPS:
        if cmd and hit.search(cmd) and not scope.search(cmd):
            return why
    return None


def task_status(d, stored=False, unreadable=None):
    """`stored`: from the store and the Marker alone, recording nothing, as a hook reads it. `unreadable`: a list that
    gets the error of a state that cannot be read."""
    import tempo_state
    try:
        s = (tempo_state.read_stored if stored else tempo_state.read)(d)
    except tempo_state.StoreError as e:  # never gone: nothing of it is stopped for that
        if unreadable is not None:
            unreadable.append(e)
        return "UNKNOWN", {}
    if s is None:
        return ("GONE" if not Path(d).exists() else "UNKNOWN"), {}
    return s.get("status") or "RUNNING", s


def _unreadable(d):
    """Whether the task in `d` is there and what it is at cannot be read."""
    import tempo_state
    try:
        tempo_state.read(d)
    except tempo_state.StoreError:
        return True
    return False


# ---------- stopping ----------

def mb(kb):
    return f"{kb / 1024:.0f} MB"


def describe(p):
    return f"pid {p['pid']}  {mb(p['rss_kb'])}  up {p['age_s'] // 3600}h{p['age_s'] % 3600 // 60:02d}m  {p['command'][:110]}"


def kill_all(pids, grace=10):
    """SIGTERM, wait up to `grace` s, then SIGKILL. Returns the PIDs still alive after that."""
    pids = [p for p in set(pids) if p not in (os.getpid(), os.getppid())]
    for p in pids:
        tempo_os.kill(p)
    end = time.monotonic() + grace
    while time.monotonic() < end and any(alive(p) for p in pids):
        time.sleep(0.2)
    left = [p for p in pids if alive(p)]
    if not left:
        return []  # nothing to wait for: most tasks end with no process of their own
    for p in left:
        tempo_os.kill(p, force=True)
    time.sleep(0.3)
    return [p for p in left if alive(p) and not _zombie(p)]


def _zombie(pid):
    if tempo_os.WINDOWS:
        return False  # an exited process leaves no entry behind
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[1][0] == "Z"
    except (OSError, IndexError):
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return out.startswith("Z") or not out


def protected(table):
    """This process, its ancestors (the shell, Claude Code) are never stopped."""
    return set(ancestors(os.getpid(), table))


def stop_order(rows):
    """Ledger rows last started first: a stack's stop must run before the stop of the engine it runs on."""
    return [r for _, r in sorted(enumerate(rows), key=lambda x: (x[1].get("started_at") or 0, x[0]), reverse=True)]


def run_stop_cmd(row):
    if not row.get("stop"):
        return None
    try:
        r = subprocess.run(tempo_os.shell(row["stop"]), cwd=row.get("cwd") or None, capture_output=True,
                           text=True, timeout=90)
        return f"exit {r.returncode}"
    except subprocess.TimeoutExpired:
        return "timed out after 90 s"


def task_targets(d, table, services_only=False, label=None):
    """Live processes that belong to task folder `d`, each with "label": its ledger label, or "run" or "worktree".
    POSIX: marked with its tag, or in a ledger process group. Windows: what win_targets finds; the worktree and
    run match only in a full teardown, so a services stop leaves runs in flight alone."""
    t = tag(d)
    rows = [r for r in load_ledger(d) if not r.get("stopped") and (label is None or r["label"] == label)]
    keep = protected(table)
    if tempo_os.WINDOWS:
        paths, runs = task_paths(d) if not services_only and label is None else ((), ())
        return {pid: dict(table[pid], label=name) for pid, name in win_targets(table, rows, keep, paths, runs).items()}
    groups = {r["pgid"]: r for r in rows if r.get("pgid")}
    out = {}
    for p in table.values():
        if p["pid"] in keep:
            continue
        m = marks(p)
        if m["tag"] == t:
            if services_only and not m["svc"]:
                continue
            if label is not None and m["svc"] != label:
                continue
            out[p["pid"]] = dict(p, label=m["svc"] or "run")
        elif p["pgid"] in groups:
            r = groups[p["pgid"]]
            if p["age_s"] <= time.time() - r.get("started_at", 0) + 5:
                out[p["pid"]] = dict(p, label=r["label"])  # started after the entry: not an older process that reused the group id
    for r in rows:  # an adopted PID that leads no group of its own
        if r.get("pid") and r.get("start") and r["pid"] not in out and r["pid"] not in keep and alive(r["pid"], r["start"], table):
            out[r["pid"]] = dict(table[r["pid"]], label=r["label"])
    return out


# A task's worktrees: <git.worktree_root>/<task-id>-<one of these> (orchestrator 1.3.0.3, 3.3, 3.8, 3.9, 6.7).
WT_NAME = r"-(wo-\d+|int|repro|base|base-read|joint)"
# Never a task's, whatever its command line names: an editor, IDE, terminal or file manager open on a worktree.
# A second guard: what Explorer launched is left alone first (_from_desktop), since no list names every app.
WIN_KEEP_RE = re.compile(r"(?i)(^|[\\/\"\s])(code|code - insiders|cursor|windsurf|zed|explorer|devenv|notepad|notepad\+\+|"
                         r"sublime_text|studio64|idea64|idea|pycharm64|webstorm64|rider64|goland64|clion64|phpstorm64|"
                         r"rubymine64|datagrip64|fleet|windowsterminal|wt|mintty|git-bash|conemu64|alacritty|wezterm-gui|"
                         r"chrome|msedge|firefox|brave|opera)\.exe\b")  # a browser `vite --open` brought up is Jorge's


def _worktrees(repo):
    """Paths of the repo's linked worktrees; [] when it is no git repo."""
    try:
        r = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line[9:] for line in r.stdout.splitlines() if line.startswith("worktree ")][1:]  # the first is the main checkout


def task_paths(d):
    """(worktrees, run folders) of task folder `d`. Worktrees: the linked worktrees of its repo (and of each workspace
    child's repo) named for the task (WT_NAME), and the absolute paths its work orders record. Runs: the run folders
    events.jsonl lists."""
    d = Path(d).resolve()
    _, s = task_status(d)
    name = re.compile(re.escape(d.name) + WT_NAME, re.I)
    repos = {d.parent.parent} | {Path(c).resolve().parent.parent for c in children_of(d)}
    wts = {w for repo in repos for w in _worktrees(repo) if name.fullmatch(re.split(r"[\\/]", w.rstrip("\\/"))[-1])}
    wts |= {w["worktree"] for w in (s.get("work_orders") or {}).values()
            if isinstance(w, dict) and re.match(r"^([A-Za-z]:)?[\\/]", w.get("worktree") or "")}
    import tempo_state
    runs = {e["dir"] for e in tempo_state.events(d) if e.get("ev") == "run" and e.get("dir")}
    return sorted(wts), sorted(runs)


def _norm(s):
    """A path or command line in one spelling: lower case, forward slashes, Git Bash's /c/ as c:/."""
    s = (s or "").replace("\\", "/").lower()
    return re.sub(r"(^|[\s\"'=;&|(])/([a-z])/", r"\1\2:/", s)


def _paths_rx(paths):
    """A regex for any of `paths` as a whole path (or a path's prefix folder) in a normalized command line."""
    alts = sorted({a for a in (_norm(str(p)).rstrip("/") for p in paths) if len(a.strip("/").split("/")) >= 2},
                  key=len, reverse=True)  # never a drive or root alone: that would match everything
    return re.compile("(?:" + "|".join(map(re.escape, alts)) + r")(?![\w.-])") if alts else None


# A process spawns what it runs (pnpm under `bash -c`) within this many seconds of its own start. Only children
# created that soon after a ledger process count as its orphans once it has exited: Windows can reuse the dead PID
# for an updater whose app (Slack, 30 minutes later) then names that PID as its parent.
ORPHAN_WINDOW_S = 10


def _ticks(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def _spawned_by(child_start, start):
    """True when `child_start` (creation ticks) falls in ORPHAN_WINDOW_S after `start`. One microsecond of slack
    below: the table's CreationDate holds whole microseconds, a GetProcessTimes value 100 ns."""
    c, s = _ticks(child_start), _ticks(start)
    return c is not None and bool(s) and -10 <= c - s <= ORPHAN_WINDOW_S * 10**7


def _users_app(p, table):
    """An editor, IDE, terminal or file manager (WIN_KEEP_RE), or Claude Code: never stopped, never walked through."""
    return bool(WIN_KEEP_RE.search(p["command"]) or WIN_KEEP_RE.search(p.get("exe") or "") or is_claude(p["pid"], table))


def _from_desktop(pid, table):
    """True when Explorer (the desktop, a shortcut, the Start menu) launched `pid` through a live chain of parents
    that holds no Claude Code: something Jorge opened on a worktree, not something the task ran there."""
    p = table.get(pid)
    while p:
        parent = table.get(p["ppid"])
        if not parent or parent["pid"] == p["pid"] or parent["age_s"] < p["age_s"]:
            return False  # the chain ends, or the "parent" is a later process holding a dead parent's PID
        if is_claude(parent["pid"], table):
            return False
        if re.search(r"(?i)(^|[\\/\"])explorer\.exe\b", parent["command"] + "\t" + (parent.get("exe") or "")):
            return True
        p = parent
    return False


def _children(table):
    """{pid: the pids of its children} of the processes of `table`, read by the parent's pid. A child counts only when
    its parent is listed and it is no older: Windows keeps a dead parent's pid, and a later process reuses it."""
    out = {}
    for p in table.values():
        parent = table.get(p["ppid"])
        if parent and p["pid"] != p["ppid"] and p["age_s"] <= parent["age_s"]:
            out.setdefault(p["ppid"], []).append(p["pid"])
    return out


def win_targets(table, rows, keep, paths=(), runs=()):
    """Windows: {pid: label} of a task's live processes, found without marks or process groups:
    - each ledger row's process (its PID, created at the row's start) and its descendants;
    - when that process already exited, the children it spawned (created within ORPHAN_WINDOW_S of it) and theirs:
      Windows keeps the dead parent's PID in ParentProcessId, so the pnpm and node a `bash -c` wrapper left behind
      still point at the ledger PID;
    - processes whose command line or executable names one of `paths` (label "worktree") or that are the
      `tempo_run.py --worker` of one of `runs` (label "run"), with their descendants, unless Explorer launched them
      (_from_desktop): an IDE, a terminal or Git Bash opened on a worktree is Jorge's.
    - each (pid, creation ticks) in the row's "tree" (note_trees) that still matches, with its descendants: a
      child spawned later than ORPHAN_WINDOW_S (`pnpm install && pnpm start`) is found this way;
    A row is a dict with "pid", "start" (creation ticks, exact or a moment before the spawn), "label", optional "tree".
    A child counts only when it is no older than its parent: a later process can reuse a dead PID. Editors, IDEs,
    terminals, Explorer and Claude Code are never targets and the walk never passes through them; nor `keep`
    (this process and its ancestors)."""
    kids = {}
    for p in table.values():
        kids.setdefault(p["ppid"], []).append(p)
    children = _children(table)
    out = {}

    def tree(pid, name):
        stack = [pid]
        while stack:
            q = stack.pop()
            if q in out or q in keep or q not in table or _users_app(table[q], table):
                continue
            out[q] = name
            stack += children.get(q, ())

    for r in rows:
        for pid, start in r.get("tree") or []:  # what note_trees wrote down while the row's process lived: exact
            if pid in table and table[pid]["start"] == start:
                tree(pid, r["label"])
        pid, holder = r.get("pid"), table.get(r.get("pid"))
        if not pid or not r.get("start"):
            continue  # no start to tell the row's process from a later one with its PID
        if holder and (holder["start"] == r["start"] or _spawned_by(holder["start"], r["start"])):
            tree(pid, r["label"])
            continue
        for c in kids.get(pid, ()):  # it exited (or a later process holds its PID): what it spawned itself
            if c["pid"] != pid and _spawned_by(c["start"], r["start"]):
                tree(c["pid"], r["label"])
    wt, rn = _paths_rx(paths), _paths_rx(runs)
    for p in table.values():
        if p["pid"] in out or p["pid"] in keep:
            continue
        text = _norm(p["command"] + "\t" + (p.get("exe") or ""))
        name = "worktree" if wt and wt.search(text) else "run" if rn and "--worker" in text and rn.search(text) else None
        if name and not _from_desktop(p["pid"], table):
            tree(p["pid"], name)
    return out


def note_trees(rows, table):
    """Windows: write into each live ledger row ("tree") the (pid, creation ticks) of its process's descendants,
    while that process still runs, so teardown finds them exactly after it exits. True when a row changed."""
    changed = False
    for r in rows:
        h = table.get(r.get("pid"))
        if r.get("stopped") or not h or not r.get("start") or h["start"] != r["start"]:
            continue
        old = r.get("tree") or []
        keep = [[p, s] for p, s in old if p in table and table[p]["start"] == s]  # drop what has exited since
        have = {(p, s) for p, s in keep}
        tree = keep + [[p, table[p]["start"]] for p in sorted(win_targets(table, [dict(r, tree=None)], set()))
                       if p != r["pid"] and (p, table[p]["start"]) not in have]
        if tree != old:
            r["tree"] = tree
            changed = True
    return changed


def refresh_trees(d):
    """note_trees on task folder `d`'s ledger, saved. Windows only; never raises."""
    if not tempo_os.WINDOWS:
        return
    try:
        table = snapshot()
        _change_ledger(d, lambda rows: bool(note_trees(rows, table)))
    except Exception:  # a note for later: never fails the command that took it
        pass


def unsure(d, rows, table, targets):
    """Windows: lines for live children of an exited ledger process that no rule took for its own (spawned later
    than ORPHAN_WINDOW_S with no tree written down, or a later holder's of a reused PID). Named, not stopped."""
    out = {}
    for r in rows:
        pid, rs = r.get("pid"), _ticks(r.get("start"))
        h = table.get(pid)
        if not pid or not rs or (h and h["start"] == r["start"]):
            continue
        for c in table.values():
            cs = _ticks(c["start"])
            if c["ppid"] == pid and c["pid"] != pid and c["pid"] not in targets and cs and cs > rs \
                    and not (h and c["age_s"] <= h["age_s"]) and not _users_app(c, table):
                out.setdefault(r["label"], []).append(
                    f"UNSURE: {d.name} {r['label']}  pid {pid} exited, but pid {c['pid']} ({c['command'][:60]}) still names "
                    f"it as parent, started {(cs - rs) // 10**7} s after it: not stopped, check it by hand")
    return out


def children_of(d, skip_running=False):
    """Child task folders; skip_running leaves out children whose own state says RUNNING."""
    import tempo_state  # inside: it imports this module at the top
    _, s = task_status(d)
    return [c["folder"] for c in (s.get("children") or {}).values()
            if c.get("folder") and not tempo_state.archived(c["folder"])
            and not (skip_running and task_status(c["folder"])[0] == "RUNNING")]


# ---------- browser profiles ----------

# Where a profile lies is the record that TEMPO made it for a task: HOME_CACHE/profiles/<tag>/<folder>. No other
# folder is ever deleted, and none is looked for by name.


def _profiles(d):
    """(the folder that holds the task's browser profiles, whether a symlink on the way leads somewhere else)."""
    folder = HOME_CACHE / "profiles" / tag(d)
    expected = os.path.join(os.path.realpath(HOME_CACHE), "profiles", folder.name)
    return folder, os.path.normcase(os.path.realpath(folder)) != os.path.normcase(expected)


def profile(a):
    d = Path(a.task).resolve()
    if _no_task(d):
        return 1
    folder, elsewhere = _profiles(d)
    if elsewhere:
        print(f"tempo_procs: refusing: {folder} is or is below a symlink, so no profile is made there", file=sys.stderr)
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    print(tempfile.mkdtemp(prefix="profile-", dir=folder))
    return 0


def _delete_profiles(d, lines, dry_run=False, stopping=()):
    """Delete the task's browser profile folders that no live process names or works in, add a line per folder to `lines`, and
    return how many could not be deleted. `stopping`: the pids a --dry-run would have stopped first. Never raises:
    it runs inside a teardown, whose STOPPED lines must not be lost."""
    bad = 0
    try:
        folder, elsewhere = _profiles(d)
        if not os.path.lexists(folder):
            return 0
        if elsewhere:
            lines.append(f"KEPT: {d.name} profile {folder} (a symlink leads out of the profile folder)")
            return 0
        entries = []
        for path in sorted(folder.iterdir()):
            real = os.path.join(os.path.realpath(folder), path.name)
            if path.is_symlink() or os.path.normcase(os.path.realpath(path)) != os.path.normcase(real):
                lines.append(f"KEPT: {d.name} profile {path} (a symlink)")
            elif path.is_dir():
                entries.append(path)
        if entries:
            try:
                table = snapshot(with_cwd=True)
            except Exception:
                table = {}
            # a table without this process is no table; without its working folder, lsof gave none (Windows has none)
            if os.getpid() not in table or not (tempo_os.WINDOWS or table[os.getpid()].get("cwd")):
                lines.append(f"KEPT: {d.name} profile {folder} (the processes cannot be listed)")
                return 0
            others = [p for pid, p in table.items() if pid not in stopping]
            commands = [_norm(p["command"]) for p in others]
            # by parts too, never the whole path: lsof may escape it, and TEMPO_CACHE may spell it in another case
            cwds = [_norm(p["cwd"]).rstrip("/").split("/") for p in others if p.get("cwd")]
            mine = _norm(folder.name)
            in_folder = any(c[-1] == mine for c in cwds)  # there, a relative path names any of the profiles
            for path in entries:
                # by tag and folder name, so that /tmp and /private/tmp read the same
                named = re.compile(r"(?<![\w.-])" + re.escape(_norm(f"{folder.name}/{path.name}")) + r"(?![\w.-])")
                pair = (mine, _norm(path.name))
                if (in_folder or any(named.search(c) for c in commands)
                        or any(pair in zip(c, c[1:]) for c in cwds)):
                    lines.append(f"KEPT: {d.name} profile {path} (a live process uses it)")
                    continue
                if not dry_run:
                    try:
                        shutil.rmtree(path)
                    except Exception as e:
                        lines.append(f"FAILED: {d.name} profile {path} ({e})")
                        bad += 1
                        continue
                lines.append(f"{'WOULD DELETE' if dry_run else 'DELETED'}: {d.name} profile {path}")
        if not dry_run and not any(folder.iterdir()):
            os.rmdir(folder)
    except Exception as e:
        lines.append(f"FAILED: {d.name} profile folder ({type(e).__name__}: {e})")
        bad += 1
    return bad


def teardown(d, services_only=False, dry_run=False, label=None, quiet=False):
    d = Path(d).resolve()
    full = not services_only and label is None
    lines, bad, began = [], 0, time.time()
    for c in ([] if label else children_of(d, skip_running=services_only)):  # a parent's wait: running children keep theirs
        cl, cb = teardown(c, services_only, dry_run, quiet=True)
        lines += cl; bad += cb
    if not dry_run:
        refresh_trees(d)  # Windows: before a stop command ends a wrapper and leaves its children orphans
    rows = load_ledger(d)
    live =[r for r in rows if not r.get("stopped") and (label is None or r["label"] == label)]
    for r in stop_order(live):  # last started first: `docker compose stop` before `docker desktop stop`
        if r.get("stop"):
            lines.append(f"{'WOULD RUN' if dry_run else 'RAN'}: {r['label']} stop: {r['stop']}"
                         + ("" if dry_run else f" ({run_stop_cmd(r)})"))
    table = snapshot()
    targets = task_targets(d, table, services_only, label)
    for p in sorted(targets.values(), key=lambda x: -x["rss_kb"]):
        lines.append(f"{'WOULD STOP' if dry_run else 'STOPPED'}: {d.name} {p['label']}  {describe(p)}")
    found = {p["label"] for p in targets.values()}
    doubt = unsure(d, live, table, targets) if tempo_os.WINDOWS else {}
    for r in live:  # its process is gone and nothing of it is left: say so, so no entry goes unaccounted for
        if r["label"] in doubt:
            lines += doubt.pop(r["label"])  # not EXITED: something may be left that no rule could tie to it
        elif r.get("pid") and r["label"] not in found and not alive(r["pid"], r.get("start"), table):
            lines.append(f"EXITED: {d.name} {r['label']}  pid {r['pid']} had already exited; nothing of it left")
    if not dry_run:
        left = set(kill_all(list(targets)))
        if tempo_os.WINDOWS and targets:  # taskkill /T misses a child whose parent died first: look again
            try:
                again = {pid: p for pid, p in task_targets(d, snapshot(), services_only, label).items() if pid not in left}
            except RuntimeError:
                again = {}
            for p in again.values():
                lines.append(f"STOPPED: {d.name} {p['label']}  {describe(p)}")
            targets.update(again)
            left |= set(kill_all(list(again))) if again else set()
        how = "taskkill" if tempo_os.WINDOWS else "SIGKILL"
        for pid in sorted(left):
            lines.append(f"FAILED: {d.name} {targets[pid]['label']}  pid {pid} still running after {how}")
        bad += len(left)
        if full:
            bad += _delete_profiles(d, lines)
        now = time.time()
        if rows:
            def mark(rows):  # read again: a start while the stop commands ran added its row, which stays live
                for r in rows:
                    if not r.get("stopped") and (label is None or r["label"] == label) and r.get("started_at", 0) <= began:
                        r["stopped"] = now
            _change_ledger(d, mark)
        # a child's folder may be gone: nowhere to log, and its parent's processes still have to be stopped
        if d.is_dir() and (targets or any(l.startswith(("RAN", "EXITED", "UNSURE", "DELETED", "FAILED", "KEPT"))
                                          for l in lines)):
            with open(d / "procs.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} teardown{' services' if services_only else ''}\n"
                        + "".join(f"  {l}\n" for l in lines))
    elif full:
        _delete_profiles(d, lines, dry_run=True, stopping=targets)
    if not lines and not quiet:
        lines.append(f"TEARDOWN: {d.name} nothing running")
    return lines, bad


# ---------- start ----------

def _no_task(d):
    """Refuse a folder that is no task: nothing started there could be recorded, listed or stopped."""
    import tempo_state
    if tempo_state.is_task(d):
        return False
    print(f"tempo_procs: refusing: {d.as_posix()} is no task, so nothing is started or adopted there", file=sys.stderr)
    return True


def _record(d, fn):
    """`_change_ledger` for the row of a process that is being added: why it could not be written, else None."""
    import tempo_state
    try:
        written = _change_ledger(d, fn)
    except (tempo_state.StoreError, OSError) as e:
        return e
    return None if written is not None else tempo_state.StoreError(f"{d.as_posix()} is no task any more")


def _refused(a, what, error):
    """One line for a `start` or `adopt` whose row the store did not take, and exit 5."""
    import tempo_state
    said = " ".join(tempo_state._said(error, [a.cmd]).split())
    print(f"REFUSED: {a.label}: {what}: {said}", file=sys.stderr)
    return 5


def _stop_unrecorded(proc, row):
    """Stop the process just started, whose row could not be written, with its tree, after its --stop: none runs
    unrecorded. Gives (the pids that still run, whether the processes could be listed)."""
    if row["stop"]:
        try:
            run_stop_cmd(row)
        except OSError:
            pass  # the process is stopped all the same
    try:
        table = snapshot()
    except (OSError, RuntimeError):
        table = {}
    listed = os.getpid() in table  # a table without this process is no table: macOS gives an empty one, and no error
    # one that exited is not listed: what it started is no older than the time since it was started
    table.setdefault(proc.pid, {"pid": proc.pid, "ppid": 0, "age_s": time.time() - row["started_at"] + 5})
    children = _children(table)
    pids = [proc.pid]
    for pid in pids:  # it grows while it is walked
        pids += [p for p in children.get(pid, ()) if p not in pids]
    pids += [p["pid"] for p in table.values() if p.get("pgid") == proc.pid and p["pid"] not in pids]
    for pid in pids:
        tempo_os.kill(pid)
    try:  # reaped here: a child that exited and is not waited for still counts as alive
        proc.wait(10)
    except subprocess.TimeoutExpired:
        tempo_os.kill(proc.pid, force=True)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            pass
    return ([proc.pid] if proc.poll() is None else []) + kill_all(pids[1:]), listed


def start(a):
    d = Path(a.task).resolve()
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        print("tempo_procs: start needs a command after --", file=sys.stderr); return 2
    if unscoped_stop(a.stop):
        print(f"tempo_procs: refusing --stop '{a.stop}': {unscoped_stop(a.stop)}", file=sys.stderr); return 2
    if _no_task(d):
        return 1
    owner = find_owner()
    import tempo_state
    try:
        register(d, owner)
    except tempo_state.StoreError as e:
        return _refused(a, "nothing was started", e)
    logs = d / "procs"; logs.mkdir(exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", a.label).strip("-")[:40] or "proc"
    log = logs / f"{slug}.log"
    args = tempo_os.shell(cmd[0]) if len(cmd) == 1 else cmd
    with open(log, "a", encoding="utf-8") as out:
        out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} start: {' '.join(cmd)}\n"); out.flush()
        since = out.tell()  # the log is appended to: the ready line must come from this start
        proc = tempo_os.spawn(args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                              cwd=a.cwd or os.getcwd(), env=task_env(d, owner, svc=slug))
    time.sleep(0.2)
    table = snapshot()
    row = {"label": slug, "pid": proc.pid, "pgid": proc.pid, "start": (table.get(proc.pid) or {}).get("start"),
           "started_at": time.time(), "command": " ".join(cmd), "cwd": a.cwd or os.getcwd(), "stop": a.stop,
           "log": str(log), "owner": owner}
    def add(rows):
        rows[:] = [r for r in rows if not (r["label"] == slug and r.get("stopped"))] + [row]
    error = _record(d, add)
    if error:
        left, listed = _stop_unrecorded(proc, row)
        still = f", still running: {' '.join(map(str, left))}" if left else ""
        if not listed:
            still += ", but the processes could not be listed, so what it started may still run"
        return _refused(a, f"its row could not be written, so pid {proc.pid} was stopped{still}", error)
    if a.ready:
        rx, end = re.compile(a.ready), time.monotonic() + a.max
        while time.monotonic() < end:
            if rx.search(log.read_bytes()[since:].decode("utf-8", "replace")):
                refresh_trees(d)  # Windows: the tree it runs now, kept for after its wrapper exits
                print(f"READY: {slug}  PID: {proc.pid}  LOG: {log.as_posix()}"); return 0
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        if proc.poll() is not None:
            print(f"EXITED: {slug}  CODE: {proc.returncode}  LOG: {log.as_posix()}"); return 1
        refresh_trees(d)
        print(f"NOT READY: {slug}  PID: {proc.pid}  after {a.max} s, still running  LOG: {log.as_posix()}"); return 1
    if proc.poll() is not None:
        print(f"EXITED: {slug}  CODE: {proc.returncode}  LOG: {log.as_posix()}"); return 1
    refresh_trees(d)
    print(f"STARTED: {slug}  PID: {proc.pid}  LOG: {log.as_posix()}\nSTOP: tempo_procs.py stop --task {d.as_posix()} --label {slug}")
    return 0


def adopt(a):
    d = Path(a.task).resolve()
    if not a.pid and not a.stop:
        print("tempo_procs: adopt needs --pid or --stop", file=sys.stderr); return 2
    if unscoped_stop(a.stop):
        print(f"tempo_procs: refusing --stop '{a.stop}': {unscoped_stop(a.stop)}", file=sys.stderr); return 2
    if _no_task(d):
        return 1
    import tempo_state
    owner = find_owner()
    try:
        register(d, owner)
    except tempo_state.StoreError as e:
        return _refused(a, "nothing was adopted", e)
    table = snapshot()
    row = {"label": re.sub(r"[^A-Za-z0-9]+", "-", a.label).strip("-"), "pid": a.pid, "started_at": time.time(),
           "stop": a.stop, "owner": owner, "cwd": os.getcwd(), "command": "adopted"}
    if a.pid:
        p = table.get(a.pid)
        if not p:
            print(f"tempo_procs: no process {a.pid}", file=sys.stderr); return 1
        if p["pid"] in protected(table):
            print("tempo_procs: refusing to adopt this shell or Claude Code", file=sys.stderr); return 2
        row.update(pgid=p["pgid"] if p["pgid"] == p["pid"] else None, start=p["start"], command=p["command"][:300])
    error = _record(d, lambda rows: rows.append(row))
    if error:
        return _refused(a, "nothing was adopted, and nothing is stopped", error)
    refresh_trees(d)
    print(f"ADOPTED: {row['label']}" + (f"  PID: {a.pid}" if a.pid else "") + (f"  STOP: {a.stop}" if a.stop else ""))
    return 0


# ---------- sweep ----------

def dead_session(pid):
    """True when Claude Code process `pid` lost its terminal: no controlling tty, and both stdin and stdout revoked
    (macOS) or a deleted tty (Linux). A headless or background session reads or writes a pipe, a file or /dev/null:
    one started with nohup or `> log` from a terminal that closed since keeps its stdin there, never its stdout.
    False on Windows, and whenever any of it cannot be read."""
    if tempo_os.WINDOWS:
        return False
    try:
        if Path("/proc/self/stat").exists():
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            ends = [os.readlink(f"/proc/{pid}/fd/{fd}") for fd in (0, 1)]
            return (stat[stat.rindex(")") + 2:].split()[4] == "0"
                    and all(e.startswith(("/dev/pts/", "/dev/tty")) and e.endswith(" (deleted)") for e in ends))
        run = lambda *c: subprocess.run(c, capture_output=True, text=True, timeout=10).stdout
        return (run("ps", "-o", "tty=", "-p", str(pid)).strip() == "??"
                and run("lsof", "-a", "-p", str(pid), "-d", "0,1", "-Fn").splitlines().count("n(revoked)") == 2)
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return False


def is_orphan(p, table):
    parent = table.get(p["ppid"]) or {}
    return p["ppid"] == 1 or bool(REAPER_RE.search(parent.get("command", ""))) or (tempo_os.WINDOWS and not parent)


def dead_trees(table, mine, keep, min_age_s):
    """{pid of a dead session: [its row, its descendants' rows]}. A descendant another live session marked as its
    own stays out, with everything below it."""
    dead = [p["pid"] for p in table.values()
            if p["pid"] not in keep and mine(p) and p["age_s"] >= min_age_s and is_claude(p["pid"], table)
            and is_orphan(p, table) and dead_session(p["pid"])]
    kids = {}
    for p in table.values():
        kids.setdefault(p["ppid"], []).append(p["pid"])
    out = {}
    for root in dead:
        rows, stack = {}, [root]
        while stack:
            pid = stack.pop()
            if pid in rows or pid in keep or not mine(table[pid]):
                continue
            owner = marks(table[pid])["owner"]
            if pid != root and owner and owner not in dead and is_claude(owner, table):
                continue
            rows[pid] = table[pid]
            stack += kids.get(pid, [])
        out[root] = list(rows.values())
    return out


def sweep(a):
    table = snapshot(with_cwd=True)
    reg, me = registry(), tempo_os.uid()
    keep = protected(table)
    leftover, inuse, suspects = [], [], []
    mine = lambda p: a.all_users or p.get("uid") == me
    dead = dead_trees(table, mine, keep, a.min_age * 60)
    in_dead = {p["pid"] for rows in dead.values() for p in rows}
    for p in table.values():
        if p["pid"] in keep or p["pid"] in dead or not mine(p):  # a dead session: only its DEAD-SESSION line
            continue
        m = marks(p)
        if m["tag"]:
            d = reg.get(m["tag"])
            status, _ = task_status(d) if d else ("UNREGISTERED", {})
            why = None
            if status == "UNKNOWN" and d and _unreadable(d):
                pass  # what this task is at cannot be told: nothing of it is a leftover
            elif m["owner"] and not is_claude(m["owner"], table):
                why = "its session ended"
            elif status in ENDED or status in ("GONE", "UNREGISTERED"):
                why = f"task {status}"
            elif status == "WAITING-ON-JORGE" and m["svc"]:
                why = "task waits on Jorge"
            if why or p["pid"] not in in_dead:  # a dead session's child in use goes with the session
                (leftover if why else inuse).append((p, Path(d).name if d else m["tag"], why or status))
            continue
        if not is_orphan(p, table) or p["age_s"] < a.min_age * 60 or NEVER_RE.search(p["command"]) or is_claude(p["pid"], table):
            continue
        cwd = p.get("cwd") or ""
        hit = SUSPECT_RE.search(p["command"])
        gone = bool(cwd) and os.path.isabs(cwd) and not os.path.isdir(cwd)
        # Windows has no working directory to read: a worktree path in the command line or executable stands in
        in_tempo = "/.tempo/" in cwd or (tempo_os.WINDOWS and not cwd and
                                         "/.tempo/worktrees/" in _norm(p["command"] + "\t" + (p.get("exe") or "")))
        if hit or in_tempo or gone:
            suspects.append((p, cwd, "folder deleted" if gone else ".tempo worktree" if in_tempo else hit.group(0)))
    tot = lambda xs: mb(sum(x[0]["rss_kb"] for x in xs))
    print(f"LEFTOVER: {len(leftover)} ({tot(leftover)})  IN USE: {len(inuse)} ({tot(inuse)})  "
          f"SUSPECT: {len(suspects)} ({tot(suspects)})  "
          f"DEAD-SESSION: {len(dead)} ({mb(sum(p['rss_kb'] for rows in dead.values() for p in rows))})")
    for p, t, why in sorted(leftover, key=lambda x: -x[0]["rss_kb"]):
        print(f"LEFTOVER: {t} ({why})  {describe(p)}")
    for p, t, why in sorted(inuse if getattr(a, "show_in_use", True) else [], key=lambda x: -x[0]["rss_kb"]):
        print(f"IN USE: {t} ({why})  {describe(p)}")
    for p, cwd, why in sorted(suspects, key=lambda x: -x[0]["rss_kb"]):
        print(f"SUSPECT: {why}  {describe(p)}  cwd {cwd or '?'}")
    for pid, rows in sorted(dead.items(), key=lambda x: -sum(p["rss_kb"] for p in x[1])):
        print(f"DEAD-SESSION: terminal gone  {describe(table[pid])}  cwd {table[pid].get('cwd') or '?'}  "
              f"with {len(rows) - 1} child process(es), {mb(sum(p['rss_kb'] for p in rows))} in all")
    bad = 0
    targets = []
    if a.kill:
        targets += [p["pid"] for p, _, _ in leftover]
    if a.kill_pid:
        allowed = {p["pid"] for p, _, _ in leftover + suspects}
        for pid in a.kill_pid:
            if pid in dead:
                targets += [p["pid"] for p in dead[pid]]  # what it left running goes with it
            elif pid in allowed:
                targets.append(pid)
            else:
                print(f"SKIPPED: pid {pid} is not a LEFTOVER, SUSPECT or DEAD-SESSION in this sweep"); bad += 1
    if targets:
        targets = list(dict.fromkeys(targets))
        left = kill_all(targets)
        print(f"STOPPED: {len(targets) - len(left)}" + (f"  FAILED: {' '.join(map(str, left))}" if left else ""))
        bad += len(left)
    return 1 if bad else 0


# ---------- preflight ----------

PREFLIGHT_MODES = ("off", "list", "stop-leftovers")
LOW_DISK_BYTES = 20 * 1024**3  # preflight warns below this much free space


def preflight_mode(repo):
    """fleet.preflight of the repo's merged config; "list" when it does not resolve."""
    try:
        v = (json.loads(cfg(repo, "resolve", "--format", "json")).get("config") or {}).get("fleet", {}).get("preflight")
    except Exception as e:
        print(f"PREFLIGHT: the config does not resolve ({type(e).__name__}); listing only", file=sys.stderr)
        return "list"
    if v is False:  # YAML reads a bare `off` as false
        return "off"
    return v if v in PREFLIGHT_MODES else "list"


def preflight(a):
    """The sweep a campaign or fleet runs before it launches. A SUSPECT or DEAD-SESSION is only ever listed."""
    mode = preflight_mode(a.repo)
    print(f"PREFLIGHT: {mode}")
    try:
        free = shutil.disk_usage(a.repo).free
    except OSError:
        free = None
    if free is not None and free < LOW_DISK_BYTES:  # a warning only: it stops no start and deletes nothing
        print(f"PREFLIGHT: LOW DISK: {free / 1024**3:.1f} GB free (below {LOW_DISK_BYTES // 1024**3} GB)")
    if mode == "off":
        return 0
    return sweep(argparse.Namespace(kill=mode == "stop-leftovers", kill_pid=None, min_age=30, all_users=False,
                                    show_in_use=False))


# ---------- session end ----------

def session_end():
    """SessionEnd hook: stop every process marked with this session as owner. Never blocks long."""
    try:
        json.load(sys.stdin)
    except Exception:
        pass
    table = snapshot()
    owner = find_owner(table)
    if not owner:
        return 0
    pids = [p["pid"] for p in table.values() if marks(p)["owner"] == owner and p["pid"] not in protected(table)]
    stops = []
    import tempo_state
    refused = False  # the store did not answer: it is not waited for a second time
    with tempo_state.short_waits():
        try:
            dirs = next((s["dirs"] for s in tempo_state.sessions() if s["pid"] == owner), [])
        except tempo_state.StoreError:  # the hook never fails a session's end: what carries the owner mark still stops
            dirs, refused = [], True
        for d in dirs:
            try:
                rows = load_ledger(d)
            except tempo_state.StoreError:
                continue
            mine = [r for r in rows if not r.get("stopped") and r.get("owner") == owner]
            stops += [r for r in stop_order(mine) if r.get("stop")]  # last started first, as teardown
            # the ledger PIDs and what they left behind too: on Windows no process carries the owner mark
            if tempo_os.WINDOWS:
                pids += [p for p in win_targets(table, mine, protected(table)) if p not in pids]
    if pids or stops:
        # Hand the work to a detached reaper: the hook returns at once, the reaper outlives the session.
        job = HOME_CACHE / f"reap-{owner}.json"
        job.parent.mkdir(parents=True, exist_ok=True)
        job.write_text(json.dumps({"pids": pids, "stops": stops, "dirs": dirs, "owner": owner}), encoding="utf-8")
        tempo_os.spawn([sys.executable, os.path.abspath(__file__), "reap-job", str(job)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env=child_env())
    try:  # the row stays: the same process can go on, and its next register opens it again
        tempo_state.end_session(owner, table.get(owner, {}).get("start"), 0 if refused else tempo_state.HOOK_WAIT)
    except (tempo_state.StoreError, OSError):
        pass
    return 0


def reap_job(path):
    job = json.loads(Path(path).read_text(encoding="utf-8"))
    for r in job["stops"]:
        run_stop_cmd(r)
    kill_all(job["pids"])
    import tempo_state
    for d in job["dirs"]:
        try:
            rows = load_ledger(d)
        except tempo_state.StoreError:
            continue
        if rows:
            def mark(rows):
                for r in rows:
                    if r.get("owner") == job.get("owner"):  # another session's services in the same task still run
                        r.setdefault("stopped", time.time())
            try:
                _change_ledger(d, mark)
                with open(Path(d) / "procs.log", "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} session ended: stopped {len(job['pids'])} process(es)\n")
            except (OSError, tempo_state.StoreError):
                pass
    Path(path).unlink(missing_ok=True)
    return 0


# ---------- main ----------

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["session-end"]:
        return session_end()
    if argv[:1] == ["reap-job"]:
        return reap_job(argv[1])
    p = argparse.ArgumentParser(prog="tempo_procs.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("start"); s.add_argument("--task", required=True); s.add_argument("--label", required=True)
    s.add_argument("--stop"); s.add_argument("--ready"); s.add_argument("--max", type=int, default=100)
    s.add_argument("--cwd"); s.add_argument("command", nargs=argparse.REMAINDER)
    ad = sp.add_parser("adopt"); ad.add_argument("--task", required=True); ad.add_argument("--label", required=True)
    ad.add_argument("--pid", type=int); ad.add_argument("--stop")
    ls = sp.add_parser("list"); ls.add_argument("--task", required=True)
    pr = sp.add_parser("profile"); pr.add_argument("--task", required=True)
    st = sp.add_parser("stop"); st.add_argument("--task", required=True); st.add_argument("--label")
    td = sp.add_parser("teardown"); td.add_argument("--task", required=True)
    td.add_argument("--services-only", action="store_true"); td.add_argument("--dry-run", action="store_true")
    sw = sp.add_parser("sweep"); sw.add_argument("--kill", action="store_true")
    sw.add_argument("--kill-pid", type=int, nargs="*"); sw.add_argument("--min-age", type=int, default=30)
    sw.add_argument("--all-users", action="store_true")
    pf = sp.add_parser("preflight"); pf.add_argument("--repo", default=".")
    rp = sp.add_parser("reap"); rp.add_argument("pids", type=int, nargs="+")
    sp.add_parser("owner")
    tg = sp.add_parser("tag"); tg.add_argument("dir")
    a = p.parse_args(argv)
    if a.cmd == "start":
        return start(a)
    if a.cmd == "adopt":
        return adopt(a)
    if a.cmd == "profile":
        return profile(a)
    if a.cmd == "list":
        d = Path(a.task).resolve()
        refresh_trees(d)
        for r in load_ledger(d):
            print(f"{'STOPPED' if r.get('stopped') else 'LEDGER'}: {r['label']}  pid {r.get('pid')}  "
                  f"{r.get('command', '')[:100]}" + (f"  stop: {r['stop']}" if r.get("stop") else ""))
        for q in task_targets(d, snapshot()).values():
            print(f"LIVE: {q['label'] if q['label'] != 'run' else 'run ' + (marks(q)['run'] or '?')}  {describe(q)}")
        return 0
    if a.cmd in ("stop", "teardown"):
        lines, bad = teardown(a.task, services_only=(a.cmd == "stop" or a.services_only),
                              dry_run=getattr(a, "dry_run", False), label=getattr(a, "label", None))
        print("\n".join(lines))
        return 1 if bad else 0
    if a.cmd == "sweep":
        return sweep(a)
    if a.cmd == "preflight":
        return preflight(a)
    if a.cmd == "reap":
        left = kill_all(a.pids)
        return 1 if left else 0
    if a.cmd == "owner":
        print(find_owner()); return 0
    if a.cmd == "tag":
        print(tag(a.dir)); return 0
    return 2


if __name__ == "__main__":
    import tempo_state  # noqa: E402  (here: it imports this module at the top)
    sys.exit(tempo_state.not_imported_exit(main))
