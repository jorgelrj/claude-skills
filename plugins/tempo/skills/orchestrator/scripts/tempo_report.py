#!/usr/bin/env python3
"""TEMPO report: file a GitHub issue on the TEMPO repo when TEMPO misbehaves mid-run.

/tempo:report runs it. Standard library only; `gh` is used when it is installed and signed in.

Usage: tempo_report.py <command> [args]
  context  [--repo DIR] [--task ID] [--full-context]
           Print a markdown block with the run's context. The TEMPO repo is public, so the default is
           safe: plugin version, OS, python, the task's local id and its flow, mode, lane, stage and
           status, a count of artifacts, other recent tasks' stage and status. Paths are written
           <repo>, <home>, <plugin>; no machine name, branch, commit subject, task state or transcript
           path. --full-context adds all of those, for a private target repo only (file refuses it
           on a public one). Reads only; changes nothing.
  file     --title T --body-file F [--label L ...] [--target OWNER/NAME] [--snapshot TASK_DIR] [--dry-run]
           [--repo DIR] [--review]
           On a public target (gh repo view --json visibility; unknown counts as public) the body is
           scrubbed first: an absolute path, an email, a ticket key (every ticket_pattern of the config
           files that apply to the repo), the remote's org or repo name. A hit prints `SCRUB: <kind>: <text>` lines and exits 1 with
           nothing filed. A clean body is filed at once: the user's asking for the report is the go-ahead.
           With --review it is not filed: it prints `REVIEW: show the user the title and body, then file
           again without --review` and exits 3. (--no-review is still accepted and does nothing.)
           File the issue. --snapshot first copies the task folder's documents (not worktrees) to
           ~/.cache/tempo/reports/<stamp>/ and adds that path to the body, so the evidence outlives
           /tempo:cleanup. With gh: ensures the `tempo` label exists, runs `gh issue create`, prints
           `ISSUE: <url>`. Without gh, or when it fails: saves the body next to the snapshot and prints
           `FALLBACK: <prefilled new-issue url>` and `BODY: <file>` (exit 2).

The target repo is --target, else $TEMPO_REPORT_REPO, else `repository` in the plugin's plugin.json.
Exit 0 filed, 1 error or scrub hit, 2 fallback (not filed: open the URL), 3 review needed.
"""
import argparse
import datetime as dt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.parse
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

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
REPORTS = Path.home() / ".cache" / "tempo" / "reports"
STATE_MD_CAP = 8000
URL_CAP = 7000  # GitHub refuses very long new-issue URLs; keep well under 8 KB
SKIP_DIRS = {"worktrees", "__pycache__", ".git", "node_modules"}
SNAPSHOT_FILE_CAP = 2 * 1024 * 1024
DEFAULT_LABELS = ["tempo", "bug"]


# ---- what may leave the machine -------------------------------------------------------------
HOME = str(Path.home())
SAFE_STATE_KEYS = ["flow", "mode", "lane", "stage", "status", "stage_since", "autopilot"]
LOCAL_ID = re.compile(r"^T-\d+$")
DEFAULT_TICKET = r"[A-Z][A-Z0-9]+-\d+"
# Default pattern only: TEMPO's own tags and common crypto and encoding names that look like ticket keys
TICKET_OK = {"UTF", "SHA", "ISO", "MD", "CVE", "RFC", "HTTP", "TLS", "SSL", "AES", "RS", "ES", "HS", "PS", "EC",
             "RSA", "TCP", "UDP", "IPV", "AC", "WO", "ESC", "GATE", "CI", "DW", "F", "D", "T", "ADR", "NO"}
TEMPO_TAGS = {"AC", "WO", "ESC", "GATE", "T"}  # all that passes when the project configures its own pattern
PUBLIC_HOSTS = {"github.com", "gitlab.com", "bitbucket.org"}
_STOP = r"[^\s`'\")>\]]"
ABS_PATH = re.compile(
    r"(?:(?<![\w./:-])|(?<=file://))(?:/(?:Users|home|private|var|opt|mnt|tmp|root|srv|etc|Volumes|workspaces?|"
    r"work|projects?|code|repos?|src|data)/" + _STOP + r"+|"
    r"[A-Za-z]:[\\/](?:Users|Documents|Projects|work|src)" + _STOP + r"*|"
    r"~/(?!\.cache/tempo/reports)" + _STOP + r"+)", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def redact(text, root=None):
    """Paths to placeholders: the repo, the plugin, then the home folder."""
    pairs = [(str(PLUGIN_ROOT), "<plugin>")]
    if root:
        pairs.append((str(root), "<repo>"))
    pairs.append((HOME, "<home>"))
    for src, dst in sorted(pairs, key=lambda x: -len(x[0])):
        if src and len(src) > 1:
            text = text.replace(src, dst)
    return text


def repo_visibility(repo):
    """PUBLIC, PRIVATE, INTERNAL, or UNKNOWN (no gh, signed out, failed). UNKNOWN is treated as public."""
    if not shutil.which("gh"):
        return "UNKNOWN"
    code, out, _ = run(["gh", "repo", "view", repo, "--json", "visibility", "-q", ".visibility"])
    out = out.strip().upper()
    return out if code == 0 and out in ("PUBLIC", "PRIVATE", "INTERNAL") else "UNKNOWN"


def _is_file(path):
    try:
        return path.is_file()
    except OSError:
        return False


def config_files(root=None, start=None):
    """The config files that can hold a ticket_pattern besides <tempo>/config.yaml: the user config file, the
    workspace file, every .tempo/config.yaml of the repo and this machine's config.local.yaml. Listed as
    tempo_config.py finds them (user_dir, find_workspace, local_file), which needs PyYAML and so is not imported."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    files = [(Path(xdg).expanduser() if xdg else Path.home() / ".config") / "tempo" / "config.yaml"]
    base = root or start
    ws = None
    if base:
        base = Path(os.path.realpath(base))
        ws = next((d for d in [base, *base.parents] if _is_file(d / ".tempo" / "workspace.yaml")), None)
    if ws:
        files.append(ws / ".tempo" / "workspace.yaml")
    if root:
        for folder, dirs, _ in os.walk(root):
            if ".tempo" in dirs:
                files.append(Path(folder) / ".tempo" / "config.yaml")
            dirs[:] = [d for d in dirs if d != ".tempo" and d not in SKIP_DIRS]
    home = Path(root) if root else ws
    if home:
        local = home / ".tempo" / "config.local.yaml"
        if root and not _is_file(local):  # a linked worktree: the main checkout's
            code, common, _ = run(["git", "-C", str(root), "rev-parse", "--path-format=absolute",
                                   "--git-common-dir"])
            if code == 0 and Path(common).name == ".git":
                local = Path(common).parent / ".tempo" / "config.local.yaml"
        files.append(local)
    return files


def _ticket_values(path):
    """(value as written, value without a trailing YAML comment, plain) of each ticket_pattern of a file. Plain is
    a `ticket_pattern: value` line; otherwise the key is quoted or sits in a one-line flow map. A file that cannot
    be read has none."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    values = []
    for line in text.splitlines():
        m = re.match(r"""\s*(?:-\s*)?(["']?)ticket_pattern\1(\s*):(\s*)(.+?)\s*$""", line)
        if not m:
            if not line.lstrip().startswith("#"):
                flow = re.finditer(r"""[{,]\s*(["']?)ticket_pattern\1\s*:(\s*)("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|"""
                                   r"""[^,{}]+)""", line)
                for f in flow:
                    gap, value = f.group(2), f.group(3)
                    if value[:1] not in "\"'":  # a plain value ends at a comment too
                        value = re.split(r"\s+#", gap + value, maxsplit=1)[0]
                    values.append((value.strip(), value.strip(), False))
            continue
        quote, before, gap, raw = m.groups()
        if not raw.strip() or gap and raw.startswith("#"):  # YAML null: nothing, or only a comment
            token = ""
        elif raw[:1] in "\"'":
            quoted = re.match(r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*')\s+#""", raw)
            token = quoted.group(1) if quoted else raw
        else:
            token = re.split(r"\s+#", raw, maxsplit=1)[0]
        values.append((raw, token, not quote and not before))
    return values


def _unquote(value, yaml=False):
    """The value without its quotes. yaml also reads the '' escape of a single-quoted value."""
    if value and value[0] in "\"'" and value[-1] == value[0]:
        quote = value[0]
        value = value[1:-1]
        if quote == '"':
            value = value.replace("\\\\", "\\")
        elif yaml:
            value = value.replace("''", "'")
    return value


def _is_null(token):
    return token in ("~", "null", "Null", "NULL") or not _unquote(token)


def _compile(value, yaml=False):
    try:
        return re.compile(_unquote(value, yaml))
    except re.error:
        return None


def _sets_pattern(raw, token):
    """True when a plain value of <tempo>/config.yaml takes the place of the default shape: as written it compiles,
    and it has no '' escape, which is read literally there."""
    escaped = token[:1] == "'" and "''" in token[1:-1]
    return not _is_null(token) and not escaped and _compile(raw) is not None


def ticket_regexes(tempo, root=None, start=None):
    """Every ticket_pattern (task.ticket_pattern and each task.trackers entry) of <tempo>/config.yaml and of the
    other config files that apply (config_files). The default shape stays unless <tempo>/config.yaml sets a
    pattern on a plain line; when <tempo> is a folder below the repo's top, the top's config.yaml has to set one too.
    Returns (pattern, configured, empty) triples: a configured pattern is held to the strict exceptions, and empty
    says that its empty matches are hits too, which they are only for a plain value of <tempo>/config.yaml."""
    found, seen = [], set()
    configured = False
    if tempo:
        own = Path(tempo) / "config.yaml"
        seen.add(os.path.realpath(own))
        for raw, token, plain in _ticket_values(own):
            written = _compile(raw) if plain else None
            if written:
                found.append((written, True, True))
            if plain:
                configured = configured or _sets_pattern(raw, token)
            rx = None if _is_null(token) else _compile(token, yaml=True)
            if rx and not (written and rx.pattern == written.pattern):
                found.append((rx, True, False))
        if configured and root and Path(os.path.realpath(root)) in Path(os.path.realpath(tempo)).parent.parents:
            top = _ticket_values(Path(root) / ".tempo" / "config.yaml")
            configured = any(plain and _sets_pattern(r, t) for r, t, plain in top)
    for path in config_files(root, start):
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        for _, token, _ in _ticket_values(path):
            rx = None if _is_null(token) else _compile(token, yaml=True)
            if rx:
                found.append((rx, True, False))
    if not configured:
        found.append((re.compile(DEFAULT_TICKET), False, False))
    return found


def remote_names(root):
    """Org, repo and host of every remote of the project's repo: names that must not appear in the issue."""
    names = set()
    if not root:
        return names
    _, out, _ = run(["git", "remote", "-v"], cwd=root)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        url = re.sub(r"^[a-z+]+://", "", parts[1])
        url = re.sub(r"^[^@/]*@", "", url)
        m = re.match(r"([^:/]+)[:/](.*)$", url)
        if not m:
            continue
        host, path = m.groups()
        if host.lower() not in PUBLIC_HOSTS:
            names.add(host)
        path = re.sub(r"\.git$", "", path.strip("/"))
        names.update(x for x in path.split("/") if len(x) > 2)
    return names


def scrub_check(body, root=None, tempo=None, target=None, *, start=None):
    """Hits as (kind, text). Empty means clean enough to publish."""
    hits = []
    for m in ABS_PATH.finditer(body):
        hits.append(("absolute path", m.group(0)))
    for m in EMAIL.finditer(body):
        hits.append(("email", m.group(0)))
    for rx, configured, empty in ticket_regexes(tempo, root, root or start):
        for m in rx.finditer(body):
            t = m.group(0)
            if LOCAL_ID.match(t) or not (t or empty):
                continue
            if configured:  # the project's own keys, #N issue numbers included: only TEMPO's own tags pass
                if re.split(r"[-_]", t)[0].upper() in TEMPO_TAGS:
                    continue
            elif (t.startswith("#") or t.startswith("/issues/") or t.isdigit()
                    or re.split(r"[-_]", t)[0].upper() in TICKET_OK):
                continue  # default shape: a bare issue number, a tag or a crypto name is not a key
            hits.append(("ticket key", t))
    own = {x.lower() for x in (target or "").split("/")} | {"tempo", "claude-skills"}
    for name in remote_names(root):
        if name.lower() in own:
            continue
        if re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", body, re.I):
            hits.append(("remote org or repo name", name))
    seen, out = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


def run(cmd, cwd=None, timeout=30):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", str(e)


def plugin_meta():
    try:
        return json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def target_repo(arg):
    if arg:
        return arg
    if os.environ.get("TEMPO_REPORT_REPO"):
        return os.environ["TEMPO_REPORT_REPO"]
    url = str(plugin_meta().get("repository", ""))
    m = re.search(r"github\.com[:/]([^/]+)/([^/.\s]+)", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def git_root(path):
    code, out, _ = run(["git", "rev-parse", "--show-toplevel"], cwd=path)
    return Path(out) if code == 0 and out else None


def _task_root(tempo):
    """Whether `tempo` is a .tempo folder with a task or a config: ~/.tempo holding only the store is none."""
    if not tempo.is_dir():
        return False
    if (tempo / "config.yaml").is_file() or (tempo / "workspace.yaml").is_file():
        return True
    try:
        return any(p.is_dir() for p in tempo.iterdir())
    except OSError:  # it cannot be told that it holds none
        return True


def find_tempo_root(repo):
    """The .tempo folder of the repo, or of the workspace folder when cwd is not in a repo."""
    start = Path(repo).resolve()
    root = git_root(start)
    if root and _task_root(root / ".tempo"):
        return root / ".tempo"
    for p in [start, *start.parents]:
        if _task_root(p / ".tempo"):
            return p / ".tempo"
    return None


def task_dirs(tempo, skipped=None):
    """[(written, folder, state)], the newest first. `skipped`, a list, gets (folder, NotImported) of each folder whose
    old files the store does not know."""
    unread = []
    found = [(st.written, d, st) for d, st in tempo_state.tasks(tempo.parent, unreadable=unread)]
    if skipped is not None:
        skipped += [(d, e) for d, e in unread if isinstance(e, tempo_state.NotImported)]
    found += [(getattr(e, "written", None) or 0.0, d, {}) for d, e in unread
              if not isinstance(e, tempo_state.NotImported)]
    found = [x for x in found if x[1].name not in SKIP_DIRS]
    found.sort(key=lambda t: t[0], reverse=True)
    return found


def transcript_path(cwd):
    """Newest Claude Code transcript for this folder: most likely the current session."""
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if not base.is_dir():
        return None
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(Path(cwd).resolve()))
    d = base / slug
    files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []
    return files[0] if files else None


def artifacts(task):
    rows = []
    for p in sorted(task.rglob("*")):
        rel = p.relative_to(task)
        if any(part in SKIP_DIRS for part in rel.parts) or rel.as_posix() == tempo_state.MARKER or not p.is_file():
            continue
        st = p.stat()
        rows.append((str(rel), st.st_size, dt.datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M")))
    return rows


def fmt_size(n):
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KB"


def cmd_context(a):
    full = a.full_context
    cwd = Path(a.repo or os.getcwd()).resolve()
    meta = plugin_meta()
    root = git_root(cwd)
    tempo = find_tempo_root(cwd)
    base = "<repo>" if root else "<workspace>"
    sub = (lambda t: t) if full else (lambda t: redact(t, root))
    out = ["## Context (collected by /tempo:report" + ("" if full else ", safe: no project data") + ")", ""]
    out.append(f"- TEMPO: {meta.get('version', '?')} at `{sub(str(PLUGIN_ROOT))}`")
    machine = f"Machine: {platform.node()} (" if full else "OS: ("
    out.append(f"- {machine}{platform.system()} {platform.release()}), python {platform.python_version()}")
    out.append(f"- Reported: {dt.datetime.now().strftime('%Y-%m-%d %H:%M %Z').strip()}")
    if root:
        _, dirty, _ = run(["git", "status", "--porcelain"], cwd=root)
        n = len([x for x in dirty.splitlines() if x.strip()])
        if full:
            _, branch, _ = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
            _, head, _ = run(["git", "log", "-1", "--format=%h %s"], cwd=root)
            out.append(f"- Repo: `{root}` on `{branch}` at {head} ({n} changed files)")
        else:
            out.append(f"- Repo: `<repo>` ({n} changed files)")
    else:
        out.append(f"- Folder: `{cwd if full else '<workspace>'}` (not a git repo: workspace task or no task)")
    if full:
        tr = transcript_path(cwd)
        if tr:
            out.append(f"- Session transcript (newest for this folder): `{tr}`")

    if not tempo:
        out += ["", "No `.tempo/` folder found: the report is not tied to a task."]
        print("\n".join(out))
        return 0
    skipped = []
    tasks = task_dirs(tempo, skipped)
    chosen = None
    if a.task:
        chosen = next((t for t in tasks if t[1].name == a.task), None)
        if not chosen and (tempo / a.task).is_dir():
            tempo_state.read(tempo / a.task)  # a folder that is not imported ends the command
            chosen = (0, tempo / a.task, {})
        if not chosen:
            print(f"ERROR: no task {a.task} under {tempo if full else base + '/.tempo'}", file=sys.stderr)
            return 1
    elif tasks:
        chosen = tasks[0]

    def tid(d):  # a folder named after a ticket key is project data: only T-NNN ids go out
        return d.name if full or LOCAL_ID.match(d.name) else "<task>"

    if chosen:
        _, d, st = chosen
        out += ["", f"### Task `{tid(d)}`" + (f" (local id on {platform.node()})" if full else " (local id)"), ""]
        out.append(f"- Folder: `{d if full else base + '/.tempo/' + tid(d)}`")
        if st:
            keys = (["flow", "mode", "lane", "stage", "status", "stage_since", "task_branch", "base_branch",
                     "pr", "autopilot", "waiting", "next"] if full else SAFE_STATE_KEYS)
            out.append("- " + ", ".join(f"{k}: {st.get(k)}" for k in keys if st.get(k) not in (None, "", [])))
            agents = st.get("agents") or []
            if agents:
                out.append(f"- Agents in flight: {len(agents)}")
            if st.get("parent") and (full or LOCAL_ID.match(str(st["parent"]))):
                out.append(f"- Parent: `{st['parent']}`")
        if st and full:
            try:
                text = tempo_state.render(st)
            except (KeyError, TypeError):  # a state with parts missing: the line above shows what it has
                text = ""
            if text:
                cut = len(text) > STATE_MD_CAP
                text = text[:STATE_MD_CAP]
                out += ["", "<details><summary>task state" + (" (cut)" if cut else "") + "</summary>", "",
                        "```markdown", text.rstrip(), "```", "", "</details>"]
        elif st:
            out += ["", "The task state is left out (it holds the request and decisions): read it in the "
                    "local snapshot named below."]
        rows = artifacts(d)
        if rows and full:
            out += ["", "<details><summary>Artifacts (" + str(len(rows)) + ")</summary>", "",
                    "| file | size | modified |", "|---|---|---|"]
            out += [f"| {r} | {fmt_size(s)} | {m} |" for r, s, m in rows[:80]]
            if len(rows) > 80:
                out.append(f"| ... {len(rows) - 80} more | | |")
            out += ["", "</details>"]
        elif rows:
            out += ["", f"- Artifacts: {len(rows)} files (names left out: they can name the project)"]
    for d, e in skipped:
        line = f"NOT IMPORTED: {e}"
        out += ["", line if full else sub(line.replace(str(d), f"{base}/.tempo/{tid(d)}"))]
    others = [t for t in tasks if not chosen or t[1] != chosen[1]][:5]
    if others:
        out += ["", "Other recent tasks: " + "; ".join(
            f"`{tid(d)}` {st.get('stage', '?')}/{st.get('status', '?')}" for _, d, st in others)]
    print("\n".join(out))
    return 0


def snapshot(task, stamp, left=None):
    """Copy the task folder, without its Marker, and write its state and events beside the files. When the store cannot
    give them, the files are copied all the same and `left`, a list, gets the error."""
    try:  # before anything is made: a task that is not imported ends the command
        state = tempo_state.read(task)
        events = [] if state is None else tempo_state.events(task)
    except tempo_state.NotImported:
        raise
    except tempo_state.StoreError as e:
        state, events = None, []
        if left is not None:
            left.append(e)
    dest = REPORTS / stamp / Path(task).name
    dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    for p in Path(task).rglob("*"):
        rel = p.relative_to(task)
        if any(part in SKIP_DIRS for part in rel.parts) or rel.as_posix() == tempo_state.MARKER or not p.is_file():
            continue
        if p.stat().st_size > SNAPSHOT_FILE_CAP:
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest / rel)
        copied += 1
    if state is not None:
        (dest / "state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (dest / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n"
                                                   for e in events), encoding="utf-8")
        copied += 2
    return dest, copied


def ensure_label(repo):
    """Create the label; gh fails harmlessly when it already exists."""
    run(["gh", "label", "create", "tempo", "--repo", repo, "--color", "5319e7",
         "--description", "TEMPO plugin: reported from a run"])


def fallback_url(repo, title, body, labels, body_file):
    base = f"https://github.com/{repo}/issues/new?"
    q = {"title": title, "labels": ",".join(labels)}
    url = base + urllib.parse.urlencode({**q, "body": body})
    if len(url) <= URL_CAP:
        return url
    note = (f"\n\n---\nThe full report did not fit the link. It is saved at `{body_file}` on "
            f"the reporter's machine: paste it here.")
    keep = len(body)
    while keep > 200:
        keep = int(keep * 0.8)
        url = base + urllib.parse.urlencode({**q, "body": body[:keep] + "\n\n[...]" + note})
        if len(url) <= URL_CAP:
            return url
    return base + urllib.parse.urlencode({**q, "body": note.strip()})


def cmd_file(a):
    repo = target_repo(a.target)
    if not repo:
        print("ERROR: no target repo: pass --target OWNER/NAME or set TEMPO_REPORT_REPO", file=sys.stderr)
        return 1
    if a.snapshot:
        try:
            tempo_state.read(a.snapshot)  # a task that is not imported ends the command, a dry run too
        except tempo_state.NotImported:
            raise
        except tempo_state.StoreError:  # this is the task to report: the snapshot says what it leaves out
            pass
    body = Path(a.body_file).read_text(encoding="utf-8")
    vis = repo_visibility(repo)
    public = vis not in ("PRIVATE", "INTERNAL")
    if public:
        if "(collected by /tempo:report)" in body:
            print("SCRUB: full context in the body of a public target: run `context` without --full-context")
            return 1
        cwd = Path(a.repo or os.getcwd()).resolve()
        root = git_root(cwd)
        tempo = find_tempo_root(cwd)

        def scrub(text):
            hits = scrub_check(text + "\n" + a.title, root, tempo, repo, start=cwd)
            if hits:
                print(f"SCRUB: {repo} is public ({vis}); rewrite these with placeholders, then file again:")
                for kind, t in hits:
                    print(f"SCRUB: {kind}: {t}")
            return not hits
        if not scrub(body):
            return 1
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    labels = a.label or DEFAULT_LABELS
    if a.snapshot and a.dry_run:
        print(f"DRY RUN: would copy {a.snapshot} to {REPORTS / stamp}")
    elif a.snapshot:
        left = []
        dest, n = snapshot(Path(a.snapshot), stamp, left)
        name = dest.name if LOCAL_ID.match(dest.name) else "<task>"
        where = f"~/.cache/tempo/reports/{stamp}/{name}" if public else str(dest)
        body += f"\n\n- Snapshot of the task folder ({n} files, worktrees left out): `{where}` on this machine\n"
        for e in left:
            print(f"SNAPSHOT: state and events left out: {e}")
            why = str(e)
            if public:  # the error can name folders
                why = ("it is a copy of a task's folder" if isinstance(e, tempo_state.NotThisFolder)
                       else "the store could not read them")
            body += f"- The snapshot has state and events left out: {why}\n"
        print(f"SNAPSHOT: {dest} ({n} files)")
        if public and not scrub(body):
            return 1
    if a.dry_run:
        print(f"DRY RUN: would file on {repo} ({vis.lower()}) with labels {','.join(labels)}: {a.title}")
        print(body)
        return 0
    if public and a.review:
        print(f"REVIEW: {repo} is public. Show the user this title and body, and file only after they "
              f"confirm: run the same command again without --review.")
        print(f"TITLE: {a.title}")
        print(body)
        return 3

    reason = "gh is not installed"
    if shutil.which("gh"):
        code, _, err = run(["gh", "auth", "status", "--hostname", "github.com"])
        if code != 0:
            reason = "gh is not signed in to github.com"
        else:
            if "tempo" in labels:
                ensure_label(repo)
            tmp = REPORTS / stamp / "issue.md"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(body, encoding="utf-8")
            base = ["gh", "issue", "create", "--repo", repo, "--title", a.title, "--body-file", str(tmp)]
            code, out, err = run(base + sum((["--label", lab] for lab in labels), []), timeout=60)
            if code != 0 and "label" in err.lower():
                print(f"WARNING: labels refused ({err.splitlines()[-1] if err else ''}); filing without them")
                code, out, err = run(base, timeout=60)
            if code == 0:
                url = next((x for x in out.splitlines() if x.startswith("https://")), out)
                print(f"ISSUE: {url}")
                return 0
            reason = f"gh issue create failed: {err.splitlines()[-1] if err else code}"

    saved = REPORTS / stamp / "issue.md"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(f"# {a.title}\n\n{body}", encoding="utf-8")
    print(f"NOT FILED: {reason}")
    print(f"BODY: {saved}")
    print(f"FALLBACK: {fallback_url(repo, a.title, body, labels, redact(str(saved)) if public else saved)}")
    return 2


def main():
    ap = argparse.ArgumentParser(description="File a TEMPO issue from a run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("context")
    c.add_argument("--repo")
    c.add_argument("--task")
    c.add_argument("--full-context", action="store_true",
                   help="everything, for a private target repo only")
    f = sub.add_parser("file")
    f.add_argument("--title", required=True)
    f.add_argument("--body-file", required=True)
    f.add_argument("--label", action="append")
    f.add_argument("--target")
    f.add_argument("--snapshot")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--repo", help="the project's folder, for the scrub check (default: cwd)")
    f.add_argument("--review", action="store_true", help="show the title and body and exit 3 instead of filing, on a public target")
    f.add_argument("--no-review", action="store_true", help="accepted for old callers; filing is the default now")
    a = ap.parse_args()
    return tempo_state.not_imported_exit(lambda: cmd_context(a) if a.cmd == "context" else cmd_file(a))


if __name__ == "__main__":
    sys.exit(main())
