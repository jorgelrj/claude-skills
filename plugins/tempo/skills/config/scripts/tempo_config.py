#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = ["pyyaml>=6", "jsonschema>=4.18"]
# ///
"""TEMPO config: check, resolve and render the YAML config files.

Files, later wins:
  1. <plugin>/skills/config/defaults.yaml
  1b. the user config file            ~/.config/tempo/config.yaml ($XDG_CONFIG_HOME/tempo/config.yaml): your settings
                                      for every project. The keys of config.yaml except docs: and notify.slack, of
                                      which only enabled counts (the rest ignored with a WARN);
                                      version is optional; a literal notify: secret in it fails, as in a committed file
  2. <workspace>/.tempo/workspace.yaml  defaults:      (found by walking up)
  3. the toolchain named by the merged settings      (workspace toolchains:)
  4. <workspace>/.tempo/workspace.yaml  repos.<name>:  (matched by path)
  5. <repo>/.tempo/config.yaml           <repo> is always the git toplevel
  5b. <package>/.tempo/config.yaml      a monorepo package's own, when --repo (or the working dir) is inside
                                      it: the nearest folder below the toplevel holding .tempo/config.yaml or
                                      .tempo/docs. Its docs: paths and excludes are relative to the package; its
                                      docs.home and docs.adr too (they resolve to toplevel-relative folders)
  5c. the user notify file            ~/.config/tempo/notify.yaml ($XDG_CONFIG_HOME/tempo/notify.yaml; $TEMPO_NOTIFY_FILE
                                      overrides both): the keys of the notify: section at its top level, secrets
                                      included, except Slack: its slack_destinations are named Slack targets a repo
                                      names with notify.slack.destination, and its top-level slack block is the
                                      destination named default. Read after the repo layers, before the machine file
                                      An error in it fails check and notify-settings only; any other command, resolve included, drops
                                      the layer and prints a WARN line on stderr
  6. <repo>/.tempo/config.local.yaml  this machine's own overrides (git-ignored; a linked worktree without one
                                      uses the main checkout's), e.g. limits.max_parallel_builders: 1
  7. env TEMPO_PUSHOVER_USER_KEY and TEMPO_PUSHOVER_APP_TOKEN set notify.pushover.user_key and .app_token over
     every file. The TEMPO_SLACK_* variables are not read: Slack is set per repo (a WARN names each one set)

Run with `uv run tempo_config.py ...` (installs pyyaml and jsonschema on the fly)
or `python3 tempo_config.py ...` when both are installed.

Commands:
  check   [FILE ...]                     validate files (default: the ones that apply to --repo)
  resolve [--format json|yaml]           print the merged config for --repo (or the workspace)
  names   [--type T] [--ticket KEY] [--slug S] [--suffix X] [--branch B] [--wo N ...]
                                         print branch names, commit and PR title templates, and the languages
                                         (language; commit_language and pr_language fall back to it). Names carry the
                                         ticket key, else the slug; a local T-NNN id never leaves .tempo/.
                                         The task branch follows the repo's convention (config, else the
                                         prefixes of its remote branches, else {type}/{ticket}); tempo/ names
                                         are local work branches only and never name the task branch
  cmd     NAME [--var k=v ...]           print one command as a shell line, env exported first. test_one prints
                                         commands.test_local when it is set
  qa      [--paths P ...]                print, as JSON, the qa.surfaces QA starts for the changed paths (and
                                         the earlier surfaces they need) in start order, env exported, plus
                                         accounts and seed, and qa.limitations when set. No surfaces:
                                         commands.run_app as one `app` surface; neither and qa.live true:
                                         NIL and exit 1
  targets [--paths P ...] [--ref REF] [--critical] [--final] [--fix] [--full] [--verify]
                                         print the platform test runs for the changed paths, scoped to the tests
                                         that match them by name or (with --ref, a commit) directly import them. A
                                         target with no scoped_command prints `# DEFERRED whole suite`: only
                                         /tempo:verify runs one (--verify). Targets with run: critical (advisory
                                         targets by default) print only with --critical or --full; run: final also
                                         with --final (the integrate after the last wave) or --fix (a fix round); a
                                         run: ci target never prints
  bars    [--paths P ...]                what an integrate of these paths runs. BARS: NONE, and nothing more, when
                                         every path is docs, images or LICENSE (plus gates.no_code_paths and the docs
                                         home's .acks.json) and none is in gates.full_paths. Else BARS: AFFECTED: the
                                         affected tests (tempo_affected.py), typecheck and lint; a BUILD: <why> line
                                         when the build runs too (no commands.typecheck, or a lockfile, toolchain or
                                         build file changed: gates.full_paths); then one ALWAYS: line per tests.always
                                         file, one WHEN: line per test file of a tests.when entry whose paths match, and
                                         one SLOW: line per tests.slow file the paths touch or mirror
  pr-size --base C --head C              the changed lines and files of a PR against pr.review_max_lines and
                                         pr.review_max_files (0: off), lockfiles and generated files left out:
                                         `PR-SIZE: OK|OVER  LINES: <n> of <max>  FILES: <n> of <max>`, or
                                         `PR-SIZE: UNKNOWN <why>`. Always exit 0: it stops nothing
  dupes   --ticket KEY --branch B ...    list open PRs and remote branches that already carry the ticket
                                         (DUPE: pr|branch <ref> <url>), other than the task's own branches
                                         and branches whose PRs all merged or closed; exit 3 when any. WARN and exit 0 when gh or the remote cannot answer
  landed  --item LABEL=TEXT ... [--skip B]  is the ticket each TEXT names merged already? `LANDED: <label> <key> ...` and exit 3
                                         when a merged PR (title or branch) or a commit on the base names it and the
                                         ticket is closed, in QA or cannot be read; a NOTE and exit 0 when it is still
                                         open (one ticket can take several PRs). --skip: the task's own branch.
                                         Nothing without a remote or a ticket; a WARN when gh cannot answer
  setup   --worktree PATH                print the shell steps that prepare a new worktree: first add the
                                         worktree.link and worktree.copy paths to the repo's info/exclude, so
                                         git add -A in a worktree never stages them; then, when the checkout
                                         is sparse, sparse-checkout disable, and when it has .gitmodules,
                                         submodule update --init --recursive; then copy, link, setup.
                                         check WARNs on a sparse checkout
  exclude                                keep .tempo/ in the repo's shared info/exclude, once: EXCLUDE: ADDED|PRESENT
                                         <file>, or EXCLUDE: FAILED <why> and exit 1 outside a git repo. Needs no
                                         valid config; a linked worktree writes the main repo's file
  teardown --worktree PATH               print the shell steps that release a worktree's resources
  repos                                  list workspace repos in dependency order
  state-db                               print the resolved state.db block as JSON; opens no store
  docs    [--format list|json] [--ref C] list the project's doc files (config docs:, plus every doc file under
                                         docs.home and the ADR folders when the home is active or set), index
                                         files first. json: rules, files (absolute), home and adr (relative to
                                         the git toplevel: the config's repo is always the toplevel; adr the
                                         default folder), adr_areas ([{area, adr}], longest prefix first),
                                         home_active and update; home_abs and adr_abs (absolute), home_local
                                         (true for a LOCAL home: under .tempo/ or gitignored and holding no
                                         tracked file, so git keeps no copy; in a linked worktree that does not
                                         hold it, home_abs is the main checkout's), scope (--repo's path inside
                                         its git repo: "" at the top, "packages/api" for a package of a
                                         monorepo), legacy_home and layers ([{role: workspace|repo|package,
                                         home_abs, active}], root first: the workspace's <root>/.tempo/docs when
                                         the repo is in a workspace and that folder exists, the repo's home,
                                         then the package's own <package>/.tempo/docs when it exists). The docs
                                         of an ACTIVE workspace layer come first in files, an ACTIVE package
                                         layer's last (json and the plain list). docs.home defaults to .tempo/docs
                                         at the git toplevel; when no block sets it and docs/index.md holds the
                                         /tempo:docs stamp or building line (a home from before 0.46.0), the
                                         home is docs and legacy_home is true. --ref: the repo's files and the
                                         home's stamp come from commit C, never the working tree, except a
                                         LOCAL home's, always read from the disk; a workspace root that is not a
                                         git repo runs it without --ref
  migrate FILE                           convert a legacy .tempo/config.md to YAML on stdout
  ticket  --text REQUEST                 print the ticket the request names first and its tracker
                                         (task.trackers, else task.tracker and task.ticket_pattern)
  ticket  KEY                            print the ticket's full body: Jira through the newest installed
                                         atlassian-multi's atl.py (found in the plugin cache, no PATH needed;
                                         a Jira-shaped key reads even with no tracker set), GitHub through
                                         gh. Failure prints TICKET-READ: FAILED <why, fix> and exits 1 or 2
  tickets (--jql Q [--project P] | --epic KEY | --sprint ID [--project P] | --board ID |
           --gh-issues [SEARCH] | --gh-project OWNER/N) [--all] [--limit N] [--account A] [--json]
                                         list a source's tickets for /tempo:campaign, done ones left out unless
                                         --all (--limit, default 100). Jira through atlassian-multi's atl.py
                                         (search with the fields summary, status, issuetype, parent, subtasks,
                                         issuelinks, description, labels, priority; --epic is parent = KEY with
                                         -p its prefix; --board pages the agile API; --account is atl's -a).
                                         GitHub through gh in --repo: issue list, or project item-list keeping
                                         issues; sub-issues and blocked-by per issue (an endpoint that fails
                                         gives none). An issue of the --repo checkout is #n, another owner/repo#n.
                                         Prints one line per ticket, TICKET: key<TAB>type<TAB>status<TAB>title
                                         <TAB>parent=<TAB>subtasks=<TAB>blocks=<TAB>blocked_by= (- when none),
                                         then TICKETS: <n> from <source>, and WARN: when --limit cut the list.
                                         --json: a JSON array of {key, tracker, title, type, status,
                                         status_category (todo|in-progress|done|?), url, parent, subtasks,
                                         links [{kind blocks|blocked_by|other, rel, key}], labels, priority,
                                         description}. Bad flags: TICKETS: FAILED <why>, exit 1; the tracker
                                         or its tool fails: TICKETS: FAILED <why>. Fix: <how>, exit 2
  ci-rules [--out FILE]                  the repo's pr.ignored_checks, pr.required_checks, pr.reviewers,
                                         pr.reviewer_wait_minutes and pr.open_findings as JSON, for `tempo_ci.py --rules FILE`. --out writes
                                         FILE and prints CI-RULES: FILE  reviewers <n>  ignored <n>
  ticket-news KEY --task DIR [--start | --ack]
                                         what changed on the ticket since the task read it. --start saves its
                                         description and the time in DIR/ticket.json, once (SNAPSHOT: or
                                         SNAPSHOT: PRESENT). Then: TICKET-NEWS: NONE since <time>, or
                                         TICKET-NEWS: <n> since <time>, a DESCRIPTION: changed block (a diff) and
                                         each comment added or edited since, TEMPO's own left out. --ack marks what
                                         the last call printed as handled. With no snapshot the task's start time
                                         counts and the description is not compared. TICKET-NEWS: FAILED <why>,
                                         exit 2, when the tracker cannot be read
  ticket-comment KEY --body-file FILE --task DIR
                                         post FILE on the ticket when its tracker has sync.qa_comment: true:
                                         TICKET-COMMENT: POSTED <where>, ALREADY <where> (the same text, once per
                                         task) or OFF (<why>); a failure is a WARN:. Exit 0 always
  sync    start|pr|merged --text REQUEST [--task DIR] [--check] [--forward]
                                         assign the request's ticket and move it to the status that tracker's
                                         sync: sets for the event (Jira via atlassian-multi's atl.py, GitHub
                                         via gh and its Projects board). A card already in the event's status
                                         is read first and left alone: SYNC: OK (already in <status>), no move.
                                         Prints ASSIGNED:/MOVED:/WARN:/SYNC: OK/SYNC: OFF
                                         lines and exits 0 whatever the tracker answers. --task records in the
                                         task's state that the sync ran (a RECORDED: line): tempo_state.py
                                         refuses BUILD, SLICES and REPOS without a due start sync recorded.
                                         --check writes nothing anywhere: SYNC: DUE or SYNC: OFF
                                         --forward moves the card only from a status TEMPO gave it (sync.start,
                                         sync.pr; with neither set, any that is not closed). Another one is
                                         left: SYNC: LEFT. One that cannot be read is a WARN: and no move
  claim   --item LABEL=TEXT ... [--apart TEXT ...] --record FILE
                                         claim the ticket each TEXT names, and its sub-tasks, before the work starts
                                         (a campaign's or a fleet's queued items): assign it and move it to
                                         sync.start, as the tracker's sync: allows. Only a card still to do and not
                                         assigned to someone else; an --apart ticket is never taken as a
                                         sub-task. FILE keeps what each card was. Prints
                                         CLAIMED:/LEFT:/WARN: lines, or CLAIM: OFF; exits 0 whatever the tracker says
  unclaim --record FILE [--item LABEL ...]
                                         hand those cards back: the status they had, no assignee; a card that moved
                                         on since is LEFT:. UNCLAIMED:/LEFT:/WARN: lines, exit 0
  keys    [PREFIX ...] [--format tsv|json]
                                         one line per config key in the schema: key, resolved value (JSON), the
                                         file that set it (default|user|workspace|config|local|unset), the source
                                         /tempo:init recorded (detected|answered|guess|default|machine) and a
                                         flag: CHANGED (value differs from the record), GUESS, UNRECORDED or -. With a
                                         user config file, stderr gets NOTE: user config: <path>
  record  --source S KEY ... [--note N]  record each key's resolved value and where it came from in
                                         .tempo/init-answers.yaml; an unchanged entry keeps its date
  notify-destinations                    print, as JSON, {file, destinations, errors}: each Slack destination of the user
                                         notify file (slack_destinations, and its slack block as default) with its mode
                                         (webhook, bot or null), enabled and where its secrets come from; never a secret.
                                         Exit 0 also for a missing or broken file (errors says why); ignores --repo
  notify-settings [--reveal]             print, as JSON, {notify, files, sources, warnings, project}: the merged notify: block
                                         (each secret as "<set>" unless --reveal, which only the notifier passes, through
                                         a pipe), the files read, where each set secret came from (file:<path>,
                                         env:<VAR> or envref:<NAME>), warnings (the user notify file readable by
                                         others, a Slack destination the file lacks, a TEMPO_SLACK_* variable that is set but
                                         not read) and project (the repo root, else the workspace root). With no repo at --repo or the working directory it merges the defaults,
                                         the user config file, the user notify file and the env only. An invalid file or an unset ${env:NAME}:
                                         the file and key on stderr, exit 1
  machine [--format lines|json]          this machine's CPUs, memory and load, and the concurrency to suggest
                                         for config.local.yaml (SUGGEST: lines) plus TEST_WORKERS per test run
Common option: --repo PATH (default: current directory).
Exit codes: 0 ok, 1 invalid config or usage error, 2 missing dependency or a tracker that cannot be read, 3 dupes or a landed ticket found,
4 (sync --task, ticket-news) old task files are not imported into the store: a NOT IMPORTED: line names the command.
"""
import argparse
import atexit
import concurrent.futures
import copy
import datetime
import difflib
import functools
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
    import jsonschema
except ImportError as e:  # pragma: no cover
    sys.stderr.write(
        f"tempo_config: missing Python package ({e.name}).\n"
        "Run it with uv:  uv run <this script> ...\n"
        "or install:      python3 -m pip install pyyaml jsonschema\n"
    )
    sys.exit(2)
if not hasattr(jsonschema, "Draft202012Validator"):  # pragma: no cover
    sys.stderr.write(
        f"tempo_config: jsonschema {getattr(jsonschema, '__version__', '?')} is too old (need 4.18+).\n"
        "Run it with uv:  uv run <this script> ...\n"
    )
    sys.exit(2)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "orchestrator" / "scripts"))
from tempo_affected import (  # noqa: E402  the one lookup of the tests a change affects, and its path rules
    IMPORT_LIMIT, PACKAGE_MARKERS, TEST_GLOBS, build_reason, by_name, fnmatch_path, importers, is_test, matches as _matches, no_code as no_code_change,
    package_of, packages_in)
import tempo_affected  # noqa: E402

CONFIG_DIR = HERE.parent
SCHEMA_PATH = CONFIG_DIR / "schema" / "tempo-config.schema.json"
DEFAULTS_PATH = CONFIG_DIR / "defaults.yaml"
REPO_FILE = Path(".tempo/config.yaml")
LOCAL_FILE = Path(".tempo/config.local.yaml")
LEGACY_FILE = Path(".tempo/config.md")
WORKSPACE_FILE = Path(".tempo/workspace.yaml")
DOC_SUFFIXES = {".md", ".mdx", ".markdown", ".rst", ".txt", ".adoc"}
DOC_SKIP_DIRS = {".git", ".tempo", "node_modules", "build", "dist", "target", ".dart_tool", ".idea", ".gradle", ".venv", "venv", "__pycache__"}
DEFAULT_INDEX = ["index.md", "README.md"]
DEFAULT_HOME = ".tempo/docs"  # /tempo:docs writes here (local: git keeps no copy); docs.adr defaults to <home>/adr
LEGACY_HOME = "docs"  # the default before 0.46.0: still the home when no block sets one and docs/index.md is TEMPO's
REPO_DOC_KEYS = ("home", "adr", "update")  # per repo: never in a workspace file's top-level docs
HOME_MARK = re.compile(r"<!--\s*tempo-docs:\s*refreshed\s+[0-9a-fA-F]{7,40}\s+\d{4}-\d{2}-\d{2}\s*-->")  # the /tempo:docs stamp line (docs skill 1.4)
BUILDING_MARK = re.compile(r"<!--\s*tempo-docs:\s*building\s*-->")  # a build in progress: the home is not active yet
NOTIFY_SECRETS = (("pushover", "user_key"), ("pushover", "app_token"), ("slack", "webhook_url"), ("slack", "bot_token"))
NOTIFY_ENV = {"TEMPO_PUSHOVER_USER_KEY": ("pushover", "user_key"), "TEMPO_PUSHOVER_APP_TOKEN": ("pushover", "app_token")}
SLACK_ENV_UNREAD = ("TEMPO_SLACK_WEBHOOK_URL", "TEMPO_SLACK_BOT_TOKEN", "TEMPO_SLACK_CHANNEL")  # read before 0.49.0; a WARN now
SLACK_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
SLACK_KEYS = ("webhook_url", "bot_token", "channel", "mention")
ENV_REF = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
URL_PASSWORD = re.compile(r"[^/\\:@]+:[^/\\]+@")  # user:pass@ (a Windows drive such as C:\a@b is none)
INTERP = re.compile(r"\$\{(env:[A-Za-z_][A-Za-z0-9_]*|workspace|repo)\}")


class ConfigError(Exception):
    pass


# ---------- loading and validation ----------

def load_yaml(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML: {e}")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level SHALL be a mapping")
    return data


def schema():
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        return json.load(f)


def rule_text(err):
    """What an error about a notify or state key says: the rule broken, never jsonschema's message, which quotes the
    offending value (and that may be a secret)."""
    v, val = err.validator, err.validator_value
    if v == "type":
        return "not of type " + " or ".join(f"'{t}'" for t in ([val] if isinstance(val, str) else val))
    if v == "pattern":
        return f"does not match {val}"
    if v == "enum":
        return "is not one of " + ", ".join(repr(x) for x in val)
    if v == "minimum":
        return f"is below {val}"
    if v == "maximum":
        return f"is above {val}"
    if v in ("anyOf", "oneOf"):
        return "is not valid under any of the given schemas"
    if v == "additionalProperties" and isinstance(err.instance, dict):
        props = err.schema.get("properties", {})
        return "unknown key(s): " + ", ".join(str(k) for k in err.instance if k not in props)
    if v == "unevaluatedProperties":
        return "unknown key(s): " + err.message.split("(")[-1].rstrip(")").replace(" were unexpected", "").replace(" was unexpected", "")
    if v == "required" and isinstance(err.instance, dict):
        return "misses " + ", ".join(str(k) for k in val if k not in err.instance)
    return f"fails {v}"


def validate(data, path):
    """Return a list of 'path: location: message' strings."""
    full = schema()
    kind = "workspaceFile" if "workspace" in data else "repoFile"
    sub = {"$schema": full["$schema"], "$defs": full["$defs"], "$ref": f"#/$defs/{kind}"}
    validator = jsonschema.Draft202012Validator(sub)
    errors = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
        loc = ".".join(str(p) for p in err.absolute_path) or "(top)"
        msg = err.message
        if {"notify", "state"} & {str(x) for x in err.absolute_path}:
            msg = rule_text(err)
        elif err.validator == "unevaluatedProperties":
            msg = "unknown key(s): " + msg.split("(")[-1].rstrip(")").replace(" were unexpected", "").replace(" was unexpected", "")
        errors.append(f"{path}: {loc}: {msg}")
    errors.extend(lint(data, path))
    return errors


def user_dir():
    """The user's TEMPO folder: $XDG_CONFIG_HOME/tempo, else ~/.config/tempo."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "tempo"


def user_config_file():
    """The user config file: config.yaml in user_dir()."""
    return user_dir() / "config.yaml"


def notify_file():
    """The user notify file: $TEMPO_NOTIFY_FILE, else $XDG_CONFIG_HOME/tempo/notify.yaml, else ~/.config/tempo/notify.yaml."""
    given = os.environ.get("TEMPO_NOTIFY_FILE")
    return Path(given).expanduser() if given else user_dir() / "notify.yaml"


def validate_notify_file(data, path):
    """The user notify file holds the keys of notify: at its top level, and slack_destinations. Return
    'path: key: message' strings that never quote a value."""
    full = schema()
    rest = {k: v for k, v in data.items() if k != "slack_destinations"}
    out = []
    named = data.get("slack_destinations")
    if isinstance(named, dict):  # a name YAML reads as a bool or a number (off, on, 123) is no string: the pattern skips it
        for k in named:
            if not isinstance(k, str):
                out.append(f"{path}: slack_destinations: name '{k}' does not match {SLACK_NAME.pattern}")
    for ref, doc, prefix in (("notify", rest, ""), ("slackDestinations", data.get("slack_destinations"), "slack_destinations")):
        if ref == "slackDestinations" and "slack_destinations" not in data:
            continue
        validator = jsonschema.Draft202012Validator({"$schema": full["$schema"], "$defs": full["$defs"], "$ref": f"#/$defs/{ref}"})
        for err in sorted(validator.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path]):
            loc = ".".join([p for p in (prefix,) if p] + [str(p) for p in err.absolute_path]) or "(top)"
            if "propertyNames" in err.relative_schema_path and isinstance(err.instance, str):
                out.append(f"{path}: {loc}: name '{err.instance}' {rule_text(err)}")  # the name is no secret
            else:
                out.append(f"{path}: {loc}: {rule_text(err)}")
    return out


def load_notify_yaml(path):
    """(data, None), or (None, error line) for the user notify file. A YAML error gives the line and column only:
    PyYAML's snippet would quote the file, which holds secrets."""
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        return None, f"{path}: not valid YAML{where}"
    except (OSError, UnicodeDecodeError):
        return None, f"{path}: cannot be read"
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None, f"{path}: top level SHALL be a mapping"
    return data, None


def notify_perm_warning(path):
    """The WARN text (no prefix) when the user notify file is readable by group or others; POSIX only."""
    if os.name != "posix" or not Path(path).is_file():
        return None
    if Path(path).stat().st_mode & 0o077:
        return f"{path} holds secrets and is readable by others: chmod 600 {path}"
    return None


def committed_secrets(data, path):
    """A literal secret under notify: in a committed file (.tempo/config.yaml, .tempo/workspace.yaml) is a finding;
    a ${env:NAME} value passes."""
    if Path(path).name not in (REPO_FILE.name, WORKSPACE_FILE.name):
        return []
    blocks = [data.get("notify")]
    if isinstance(data.get("defaults"), dict):
        blocks.append(data["defaults"].get("notify"))
    if isinstance(data.get("repos"), dict):
        blocks += [e.get("notify") for e in data["repos"].values() if isinstance(e, dict)]
    out = []
    for b in blocks:
        for ch, key in NOTIFY_SECRETS:
            v = b.get(ch, {}).get(key) if isinstance(b, dict) and isinstance(b.get(ch), dict) else None
            if v not in (None, "") and not (isinstance(v, str) and ENV_REF.fullmatch(v)):
                where = (".tempo/config.local.yaml, or a named destination in ~/.config/tempo/notify.yaml "
                         "(`${env:NAME}` allowed there)" if ch == "slack" else
                         "~/.config/tempo/notify.yaml, .tempo/config.local.yaml or an env var")
                out.append(f"{path}: notify.{ch}.{key}: a secret in a committed file; put it in {where}")
    return out


def notify_layer(holder, path, srcs, errors, ctx):
    """holder is a layer's mapping that may carry notify:. Note where each secret it sets comes from (a later layer
    wins), then fill its ${env:NAME} values here, so an unset one names this file. Replaces holder['notify']."""
    block = holder.get("notify") if isinstance(holder, dict) else None
    if not isinstance(block, dict):
        return
    slack = block.get("slack")
    if isinstance(slack, dict):  # the last layer that names a destination or sets a secret decides which one the repo uses
        if slack.get("destination"):
            block["slack"] = slack = {**slack, "webhook_url": None, "bot_token": None, "channel": None}
        elif slack.get("webhook_url") or slack.get("bot_token"):
            block["slack"] = slack = {**slack, "destination": None}
    for ch, key in NOTIFY_SECRETS:
        sub = block.get(ch)
        if isinstance(sub, dict) and key in sub:
            v = sub[key]
            if v is None:
                srcs.pop(f"{ch}.{key}", None)
            elif isinstance(v, str):
                m = ENV_REF.fullmatch(v)
                srcs[f"{ch}.{key}"] = f"envref:{m.group(1)}" if m else f"file:{path}"
    if isinstance(slack, dict):  # channel and mention hold no secret: only an env reference is noted, to know a variable is read
        for key in ("channel", "mention"):
            m = ENV_REF.fullmatch(slack[key]) if isinstance(slack.get(key), str) else None
            if m:
                srcs[f"slack.{key}"] = f"envref:{m.group(1)}"
            elif key in slack:
                srcs.pop(f"slack.{key}", None)
    if isinstance(slack, dict):  # an unset ${env:NAME} costs this layer's key only: null, and the name kept for a WARN
        for key in SLACK_KEYS:
            if key not in slack:
                continue
            srcs.pop(f"unset.slack.{key}", None)  # a layer that sets the key (null included) clears an earlier record
            v = slack[key]
            missing = [n for n in ENV_REF.findall(v) if n not in os.environ] if isinstance(v, str) else []
            if missing:
                block["slack"] = slack = {**slack, key: None}
                srcs[f"unset.slack.{key}"] = missing[0]
    errs = []
    holder["notify"] = interpolate(block, ctx, "notify", errs)
    errors.extend(f"{path}: {e}" for e in errs)


def slack_still_sends(notify):
    """Whether Slack still sends for a resolved notify block: notify and notify.slack are not off and a mode is left
    (bot_token with channel, or webhook_url)."""
    slack = (notify or {}).get("slack") or {}
    return ((notify or {}).get("enabled") is not False and slack.get("enabled") is not False
            and bool(slack.get("webhook_url") or (slack.get("bot_token") and slack.get("channel"))))


def unset_tail(merged, project):
    return f"Slack is sent for {project} without it" if slack_still_sends(merged.get("notify")) else f"nothing is sent to Slack for {project}"


def slack_destination(name, dest, path, errors, ctx):
    """A named destination of the user notify file (or its legacy slack block, as default): the destination with every
    key present, and where each secret comes from (file:<path> or envref:<NAME>). Its ${env:NAME} values are filled here.
    A key whose ${env:NAME} is unset is null, and the entry's "unset" maps that key to the name: it costs this
    destination that key, never a finding that drops the file. name is the key the findings use."""
    srcs = {}
    for key in SLACK_KEYS:
        v = dest.get(key)
        if isinstance(v, str):
            m = ENV_REF.fullmatch(v)
            if m:
                srcs[f"slack.{key}"] = f"envref:{m.group(1)}"
            elif key in ("webhook_url", "bot_token"):  # channel and mention are no secrets: only an env reference is noted
                srcs[f"slack.{key}"] = f"file:{path}"
    unset, filled = {}, {}
    for key, v in dest.items():
        missing = [n for n in ENV_REF.findall(v) if n not in os.environ] if isinstance(v, str) else []
        if missing:
            unset[key] = missing[0]
            filled[key] = None
        else:
            errs = []
            filled[key] = interpolate(v, ctx, f"{name}.{key}", errs)
            errors.extend(f"{path}: {e}" for e in errs)
    return {"slack": {"enabled": True, **{k: None for k in SLACK_KEYS}, **filled}, "sources": srcs, "unset": unset, "where": name}


def split_notify_file(data, path, ctx, errors, warns):
    """The user notify file's parts: (the layer merged into every repo, the Slack destinations). The layer is the file
    without its slack and slack_destinations, plus slack.enabled false when the legacy slack block says so. The
    destinations are {name: {"slack": {...}, "sources": {...}}}; the legacy block is the one named default unless
    slack_destinations has a default."""
    layer = {k: v for k, v in data.items() if k not in ("slack", "slack_destinations")}
    legacy = data.get("slack") if isinstance(data.get("slack"), dict) else None
    if legacy is not None and legacy.get("enabled") is False:
        layer["slack"] = {"enabled": False}
    named = data.get("slack_destinations") if isinstance(data.get("slack_destinations"), dict) else {}
    dests = {name: slack_destination(f"slack_destinations.{name}", d or {}, path, errors, ctx) for name, d in named.items()}
    if legacy and (legacy.get("webhook_url") or legacy.get("bot_token")):  # a block with no secret is no destination
        if "default" in dests:
            warns.append(f"WARN: {path}: slack: ignored, slack_destinations.default is set")
        else:
            dests["default"] = slack_destination("slack", {k: v for k, v in legacy.items() if k != "destination"}, path, errors, ctx)
    return layer, dests


def redact_notify(cfg):
    """A copy of cfg with each set secret under notify: shown as <set>."""
    out = copy.deepcopy(cfg)
    n = out.get("notify")
    if isinstance(n, dict):
        for ch, key in NOTIFY_SECRETS:
            if isinstance(n.get(ch), dict) and n[ch].get(key) is not None:
                n[ch][key] = "<set>"
    return out


def state_location_warning(cfg, repo):
    """The WARN text when the repo names a place for the state database that differs from this machine's, else None.
    It reads the machine file and opens no database."""
    named = cfg["state"]["db"].get("location")
    if not named:
        return None
    sys.path.insert(0, str(STATE_SCRIPT.parent))
    import tempo_os
    import tempo_procs
    place = lambda p: os.path.normcase(os.path.realpath(os.path.expanduser(p)))
    machine, path = str(Path.home() / ".tempo" / "tempo.db"), tempo_procs.machine_file()
    try:
        entry = json.loads(tempo_os.read_text(path) or "{}").get("state_db")
        if entry is not None:
            machine = entry["location"]
        if place(named) == place(machine):
            return None
    except (tempo_os.Unreadable, ValueError, AttributeError, TypeError, KeyError) as e:
        return f"state.db.location names {named}, and this machine's place cannot be read from {path}: {e}"
    python = "python" if tempo_os.WINDOWS else "python3"  # Windows may have no python3
    lines = tempo_os.command_lines([python, str(STATE_SCRIPT), "db", "use", "--repo", str(repo)])
    move = lines[0][1] if len(lines) == 1 else " or in ".join(f"{shell}: {line}" for shell, line in lines)
    joint = ", in " if len(lines) > 1 else ": "
    return (f"state.db.location names {named}, but this machine's database is {machine}. To move it"
            f"{joint}{move}")


def state_location_problem(value):
    """What is wrong with state.db.location, else None. The text never holds the value: it may carry a password."""
    value = ENV_REF.sub(lambda m: os.environ.get(m.group(1), m.group(0)), value)
    if URL_PASSWORD.search(value):
        return "holds a password (user:pass@); name the environment variable that holds it in state.db.password_env"
    if "${env:" in value:  # an unset variable: resolving the config names it
        return None
    home = value == "~" or value.startswith(("~/", "~" + os.sep))  # "~tempo.db" expands to nothing
    if home or value.startswith(("${repo}", "${workspace}")) or os.path.isabs(value):
        return None
    return "SHALL be an absolute or ~ path, or null"


def lint(data, path):
    """Rules the schema cannot express."""
    out = committed_secrets(data, path)
    blocks = []
    if "workspace" in data:
        blocks.append(("defaults", data.get("defaults") or {}))
        for name, entry in (data.get("repos") or {}).items():
            blocks.append((f"repos.{name}", entry or {}))
        names = set((data.get("repos") or {}).keys())
        for name, entry in (data.get("repos") or {}).items():
            for dep in (entry or {}).get("depends_on", []) or []:
                if dep not in names:
                    out.append(f"{path}: repos.{name}.depends_on: unknown repo '{dep}'")
        chains = data.get("toolchains") or {}
        for name, tc in chains.items():
            seen, cur = {name}, (tc or {}).get("extends")
            while cur:
                if cur not in chains:
                    out.append(f"{path}: toolchains.{name}.extends: unknown toolchain '{cur}'")
                    break
                if cur in seen:
                    out.append(f"{path}: toolchains.{name}.extends: cycle through '{cur}'")
                    break
                seen.add(cur)
                cur = (chains[cur] or {}).get("extends")
        for loc, block in blocks:
            tc = block.get("toolchain")
            if tc and tc not in chains:
                out.append(f"{path}: {loc}.toolchain: unknown toolchain '{tc}'")
        try:
            repo_order(data)
        except ConfigError as e:
            out.append(f"{path}: repos: {e}")
        for key in REPO_DOC_KEYS:
            if key in (data.get("docs") or {}):
                out.append(f"{path}: docs.{key}: belongs in a repo entry, defaults: or the repo's config.yaml; "
                           "the top-level docs: are the workspace's shared docs.")
    else:
        blocks.append(("", data))
    for loc, block in blocks:
        if not isinstance(block, dict):
            continue  # the schema names a wrong type
        state = block.get("state") if isinstance(block.get("state"), dict) else {}
        location = state["db"].get("location") if isinstance(state.get("db"), dict) else None
        why = state_location_problem(location) if isinstance(location, str) else None
        if why:
            out.append(f"{path}: {loc + '.' if loc else ''}state.db.location: {why}")
        docs = block.get("docs") if isinstance(block.get("docs"), dict) else {}
        adr = docs.get("adr")
        folders = [("home", docs.get("home"))] + ([(f"adr.{k}", v) for k, v in adr.items()] if isinstance(adr, dict)
                                                  else [("adr", adr)])
        for key, val in folders:
            if not isinstance(val, str):
                continue
            if not_inside(val):
                out.append(f"{path}: {loc + '.' if loc else ''}docs.{key}: '{val}' SHALL be a folder inside the repo, relative to its root.")
            elif doc_rel(val) == ".":
                out.append(f"{path}: {loc + '.' if loc else ''}docs.{key}: '{val}' is the repo root; name a folder inside it.")
        if isinstance(adr, dict):
            seen = {}
            for k, v in adr.items():
                where = f"{path}: {loc + '.' if loc else ''}docs.adr"
                if k != "*" and (not_inside(k) or doc_rel(k) == "."):
                    out.append(f"{where}: key '{k}' SHALL be a code path prefix inside the repo, relative to its root, or \"*\" (the default).")
                if isinstance(v, str) and doc_rel(v) in seen:
                    out.append(f"{where}: '{k}' and '{seen[doc_rel(v)]}' share the folder '{v}'; give each area its own.")
                elif isinstance(v, str):
                    seen[doc_rel(v)] = k
        git = block.get("git") if isinstance(block.get("git"), dict) else {}
        wob = git.get("work_order_branch")
        if isinstance(wob, str) and wob.startswith("{branch}/"):
            out.append(f"{path}: {loc + '.' if loc else ''}git.work_order_branch: '{wob}' puts a branch below the task branch; git cannot hold both. Use '{{branch}}-wo-{{nn}}'.")
        br = git.get("branch")
        if isinstance(br, str) and not any(k in br for k in ("{task}", "{ticket}", "{slug}")):
            out.append(f"{path}: {loc + '.' if loc else ''}git.branch: '{br}' has no {{ticket}} or {{slug}}; every task would share one branch.")
        if isinstance(br, str) and br.startswith(LOCAL_PREFIX):
            out.append(f"{path}: {loc + '.' if loc else ''}git.branch: '{br}' is pushed and opens the PR; '{LOCAL_PREFIX}' names local work branches only. Use the repo's convention or '{{type}}/{{ticket}}'.")
        for key, val in (git.get("branch_types") or {}).items():
            if key not in BRANCH_TYPES:
                out.append(f"{path}: {loc + '.' if loc else ''}git.branch_types.{key}: not a conventional type ({', '.join(BRANCH_TYPES)}).")
            elif isinstance(val, str) and val.rstrip("/") == LOCAL_PREFIX.rstrip("/"):
                out.append(f"{path}: {loc + '.' if loc else ''}git.branch_types.{key}: '{val}' would push a tempo/ branch.")
        for key, tpl in (("git.commit.message", (git.get("commit") or {}).get("message")),
                         ("pr.title", (block.get("pr") or {}).get("title"))):
            if isinstance(tpl, str) and LOCAL_ID.search(tpl):
                out.append(f"{path}: {loc + '.' if loc else ''}{key}: '{tpl}' holds a local task id; use {{ticket}}.")
        task = block.get("task") or {}
        if task.get("trackers") and ("tracker" in task or "ticket_pattern" in task):
            out.append(f"{path}: {loc + '.' if loc else ''}task: trackers replaces tracker and ticket_pattern; remove those two.")
        for i, tr in enumerate(task.get("trackers") or [], 1):
            where = f"{path}: {loc + '.' if loc else ''}task.trackers[{i}]"
            try:
                re.compile(tr.get("ticket_pattern", ""))
            except re.error as e:
                out.append(f"{where}.ticket_pattern: not a regex ({e}).")
            sync = tr.get("sync") or {}
            if sync and tr.get("type") not in ("jira", "github"):
                out.append(f"{where}.sync: TEMPO syncs jira and github tickets only, not {tr.get('type')}.")
            if sync.get("project") and tr.get("type") != "github":
                out.append(f"{where}.sync.project: a GitHub Projects board; only a github tracker has one.")
        for key in ("build_scoped", "lint_scoped"):
            val = (block.get("commands") or {}).get(key)
            if isinstance(val, str) and "{package}" not in val:
                out.append(f"{path}: {loc + '.' if loc else ''}commands.{key}: '{val}' has no {{package}}; it would run "
                           f"the same command for every touched package. Add {{package}} or use commands.{key[:-7]}.")
        related = (block.get("commands") or {}).get("test_related")
        if isinstance(related, str) and "{files}" not in related:
            out.append(f"{path}: {loc + '.' if loc else ''}commands.test_related: '{related}' has no {{files}}; it would "
                       "run the same tests for every change. Add {files} or use commands.test.")
        seen = set()
        for sf in (block.get("qa") or {}).get("surfaces") or []:
            for dep in sf.get("needs") or []:
                if dep not in seen:
                    out.append(f"{path}: {loc + '.' if loc else ''}qa.surfaces.{sf.get('name')}.needs: '{dep}' is not a surface listed before it; list order is start order.")
            seen.add(sf.get("name"))
    return out


# ---------- trackers ----------

def trackers(cfg):
    """task.trackers, or the older single task.tracker and task.ticket_pattern as a list of one."""
    t = cfg.get("task") or {}
    return t.get("trackers") or [{"type": t.get("tracker", "none"), "ticket_pattern": t.get("ticket_pattern")}]


def find_ticket(cfg, text):
    """(key, tracker) for the ticket that appears first in text; a tie goes to the earlier tracker."""
    best = None
    for tr in trackers(cfg):
        for m in re.finditer(tr.get("ticket_pattern") or r"(?!x)x", text):
            key = m.group(1) if m.groups() else m.group(0)
            if LOCAL_ID.fullmatch(key):
                continue  # a local T-NNN id is never a ticket
            if best is None or m.start() < best[0]:
                best = (m.start(), key, tr)
            break
    return (best[1], best[2]) if best else (None, None)


# Not read in a review: lockfiles, and what a tool writes.
UNREVIEWED = re.compile(
    r"(^|/)([^/]+\.lock|[^/]+\.lockfile|package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.ya?ml|bun\.lockb|go\.sum|Package\.resolved)$|"
    r"\.(g|freezed|gr|mocks|pb|pbenum|pbjson|pbgrpc)\.dart$|\.pb\.go$|_pb2(_grpc)?\.pyi?$|\.min\.(js|css)$|\.(js|css)\.map$|\.generated\.[^/]+$|"
    r"\.snap$|(^|/)(__generated__|__snapshots__|generated|node_modules|vendor)/", re.I)


def pr_size(repo, base, head):
    """(changed lines, changed files) of base...head as a reviewer meets them."""
    out = _run(["git", "diff", "--numstat", "-M", "-z", f"{base}...{head}"], repo).split("\0")
    lines = files = i = 0
    while i < len(out) and out[i]:
        added, gone, path = out[i].lstrip("\n").split("\t", 2)
        i += 1
        if not path:  # a rename: its old and new name follow
            path, i = out[i + 1], i + 2
        if not UNREVIEWED.search(path):
            files += 1
            lines += sum(int(n) for n in (added, gone) if n != "-")
    return lines, files


def _run(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60, env={**os.environ, "PYTHONIOENCODING": "utf-8"})  # atl.py and gh: UTF-8 on Windows too
    if r.returncode:
        lines = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"exit {r.returncode}")
    return r.stdout


def find_dupes(ticket, own, prs, heads):
    """DUPE lines for open PRs (gh pr list JSON, any state) and remote heads (ls-remote text) that name the
    ticket, other than the task's own branches. A branch whose PRs are all merged or closed is stale, not a
    dupe. PD-12 never matches PD-123."""
    key = re.compile(r"(?<![A-Za-z0-9])" + re.escape(ticket) + r"(?![0-9])", re.I)
    out, seen = [], set(own)
    for pr in prs:
        ref = pr.get("headRefName") or ""
        if pr.get("state", "OPEN") != "OPEN":
            continue
        if ref not in seen and (key.search(ref) or key.search(pr.get("title") or "")):
            out.append(f"DUPE: pr {ref} {pr.get('url') or ''}".rstrip())
            seen.add(ref)
    seen |= {pr.get("headRefName") for pr in prs}  # an open one already printed; the rest ended
    for line in heads.splitlines():
        ref = line.split("\t", 1)[-1].removeprefix("refs/heads/")
        if ref not in seen and key.search(ref):
            out.append(f"DUPE: branch {ref}")
            seen.add(ref)
    return out


IN_QA = {"qa", "in qa"}  # merged and handed to QA: open on the tracker, yet nothing left to build


def landed(cfg, cwd, key, skip=()):
    """(word, text) of a ticket that a merged PR or a commit on the base names: LANDED when the ticket is not open any
    more (or cannot be read), NOTE when it is; WARN when gh cannot answer; None when nothing names it."""
    number = key.lstrip("#")
    named = re.compile(rf"(?:#|\bgh-|\bissues?[-/]){number}(?![0-9])" if number.isdigit()
                       else r"(?<![A-Za-z0-9])" + re.escape(key) + r"(?![0-9])", re.I)
    where = warn = None
    try:
        prs = json.loads(_run(["gh", "pr", "list", "--state", "merged", "--limit", "200", "--search", number,
                               "--json", "headRefName,url,title,mergedAt"], cwd) or "[]")
        hits = [p for p in prs if p.get("headRefName") not in skip
                and (named.search(p.get("title") or "") or named.search(p.get("headRefName") or ""))]
        hits.sort(key=lambda p: p.get("mergedAt") or "")
        if hits:
            if (hits[-1].get("title") or "").lower().startswith("revert"):
                return None  # its change was taken out again
            where = f"PR {hits[-1].get('url')}"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        warn = f"merged PRs of {key} not checked: gh did not answer ({' '.join(str(e).split())})"
    base = (cfg.get("git") or {}).get("base_branch") or (cfg.get("pr") or {}).get("base")
    if not where and base:
        try:
            log = _run(["git", "log", "-n", "2000", "--format=%h %s", f"origin/{base}", "--"], cwd).splitlines()
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            log = []
        hit = next((x for x in log if named.search(x.split(" ", 1)[-1])), None)
        if hit and not hit.split(" ", 1)[-1].lower().startswith("revert"):
            where = f"commit {hit.split(' ', 1)[0]} on origin/{base}"
    if not where:
        return ("WARN", warn) if warn else None
    said = ticket_state(cfg, cwd, key).removeprefix("TICKET-STATE: ")
    if said.startswith(f"{key} OPEN") and said.split(" OPEN ", 1)[-1].strip().lower() not in IN_QA:
        return "NOTE", f"{key} has merged work ({where}) and is still open: build only what is left"
    return "LANDED", f"{key} is merged already ({where}); ticket: {said.removeprefix(key).strip() or 'unknown'}"


def atl_script():
    """The newest installed atlassian-multi atl.py, or None."""
    cache = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "plugins" / "cache"
    hits = list(cache.glob("*/atlassian-multi/*/skills/atlassian-multi/scripts/atl.py"))
    # newest by parsed version (0.10.0 beats 0.9.0), the way the atl shim picks; mtime only breaks a tie
    ver = lambda p: ([int(x) for x in re.findall(r"\d+", p.parents[3].name)], p.stat().st_mtime)
    return max(hits, key=ver) if hits else None


JIRA_KEY = re.compile(r"[A-Z][A-Z0-9_]+-\d+")


def read_ticket(cfg, cwd, key):
    """(exit code, text) for the ticket's full body, read through the tracker's tool, never through PATH.
    Never a silent skip: when the body cannot be read, the text starts with `TICKET-READ: FAILED` and says why and how to fix it."""
    key = key.strip()
    found, tr = find_ticket(cfg, key)
    if not found:  # a capture-group pattern drops the # it matched with: `215` is `#215`
        found, tr = find_ticket(cfg, "#" + key.lstrip("#"))
    if (not found or tr["type"] == "none") and JIRA_KEY.fullmatch((found or key).upper()):
        found, tr = (found or key).upper(), {"type": "jira"}  # a Jira-shaped key with no (or `none`) tracker still reads
    if not found:
        return 1, f"TICKET-READ: FAILED {key} matches no tracker's ticket_pattern (task.trackers); read it by hand and say so"
    key = found
    if tr["type"] == "jira":
        atl = atl_script()
        if not atl:
            return 2, (f"TICKET-READ: FAILED {key}: atlassian-multi is not installed. Fix: claude plugin install "
                       "atlassian-multi@jorgelrj-skills, then run `atl init` once in your terminal. Do not go on "
                       "from the title alone without flagging that the ticket body was not read.")
        try:
            return 0, _run([sys.executable, str(atl), "jira", "get", key, "--comments", "1000"], cwd).rstrip("\n")
        except Exception as e:
            return 2, (f"TICKET-READ: FAILED {key}: {e}. Fix: `atl doctor` shows the accounts and what is wrong; "
                       "`atl init` sets them up. Do not go on from the title alone without flagging that the body was not read.")
    if tr["type"] == "github":
        try:
            body = _run(["gh", "issue", "view", key.lstrip("#")], cwd).rstrip("\n")
        except Exception as e:
            return 2, f"TICKET-READ: FAILED {key}: {e}. Fix: gh auth status. Do not go on from the title alone without flagging it."
        try:  # with no terminal, `gh issue view` prints the body alone and `--comments` the comments alone
            said = _run(["gh", "issue", "view", key.lstrip("#"), "--comments"], cwd).strip("\n")
        except Exception as e:
            return 0, f"{body}\n\nCOMMENTS: not read ({' '.join(str(e).split())})"
        return 0, f"{body}\n\n## Comments\n{said}" if said else body
    return 1, f"TICKET-READ: FAILED no reader for tracker type {tr['type']}"


JIRA_CLOSED = {"done", "closed", "resolved", "cancelled", "won't do"}


def ticket_state(cfg, cwd, task_id):
    """One TICKET-STATE line for the task's ticket; every failure to read it is UNKNOWN, never an error exit."""
    tid = task_id.strip()
    if LOCAL_ID.fullmatch(tid):
        return f"TICKET-STATE: NONE {tid}"
    plain = tid.lstrip("#")
    key, tr = None, None
    for form in dict.fromkeys([plain, re.sub(r"-\d+$", "", plain)]):
        for text in (form, "#" + form):  # a capture-group pattern drops the # it matched with
            k, t = find_ticket(cfg, text)
            if k and k.lstrip("#") == form:  # a hit for another key (a longer id, a digit inside) is no match
                key, tr = k, t
                break
        if key:
            break
    if not key or tr.get("type") == "none":
        return f"TICKET-STATE: NONE {tid}"
    try:
        if tr["type"] == "github":
            state = (json.loads(_run(["gh", "issue", "view", key.lstrip("#"), "--json", "state"], cwd)).get("state") or "").strip()
            if not state:
                return f"TICKET-STATE: UNKNOWN {key} gh gave no state"
            return f"TICKET-STATE: {key} {'CLOSED' if state.upper() == 'CLOSED' else 'OPEN'} {state}"
        if tr["type"] == "jira":
            atl = atl_script()
            if not atl:
                return f"TICKET-STATE: UNKNOWN {key} atlassian-multi is not installed"
            body = _run([sys.executable, str(atl), "jira", "get", key], cwd)
            m = re.search(r"^type: .*?\| status: (.*?) \| priority: ", body, re.M)
            if not m:
                return f"TICKET-STATE: UNKNOWN {key} atl printed no status line"
            status = m.group(1).strip()
            return f"TICKET-STATE: {key} {'CLOSED' if status.lower() in JIRA_CLOSED else 'OPEN'} {status}"
    except Exception as e:
        return f"TICKET-STATE: UNKNOWN {key} {' '.join(str(e).split()) or type(e).__name__}"
    return f"TICKET-STATE: UNKNOWN {key} no reader for tracker type {tr['type']}"


def github_move(cwd, number, project, status):
    owner, num = project.rsplit("/", 1)
    url = _run(["gh", "issue", "view", number, "--json", "url", "-q", ".url"], cwd).strip()
    # item-add returns the issue's existing item when it is already on the board
    item = json.loads(_run(["gh", "project", "item-add", num, "--owner", owner, "--url", url, "--format", "json"], cwd))["id"]
    pid = json.loads(_run(["gh", "project", "view", num, "--owner", owner, "--format", "json"], cwd))["id"]
    fields = json.loads(_run(["gh", "project", "field-list", num, "--owner", owner, "--format", "json", "--limit", "100"], cwd))["fields"]
    field = next((f for f in fields if f.get("name") == "Status" and f.get("options")), None)
    if not field:
        raise RuntimeError(f"project {project} has no Status field")
    opt = next((o for o in field["options"] if o["name"].lower() == status.lower()), None)
    if not opt:
        raise RuntimeError(f"no status '{status}' on {project}; it has: " + ", ".join(o["name"] for o in field["options"]))
    _run(["gh", "project", "item-edit", "--id", item, "--project-id", pid, "--field-id", field["id"],
          "--single-select-option-id", opt["id"]], cwd)


def github_status(cwd, number, project):
    """The Status option name the issue's item has on the Projects board, or None when it is not on the board
    or has no status."""
    owner, num = project.rsplit("/", 1)
    url = _run(["gh", "issue", "view", number, "--json", "url", "-q", ".url"], cwd).strip()
    items = json.loads(_run(["gh", "project", "item-list", num, "--owner", owner, "--format", "json", "--limit", "1000"], cwd))["items"]
    item = next((i for i in items if (i.get("content") or {}).get("url") == url), None)
    return (item or {}).get("status") or None


def jira_status(base, key, cwd):
    """The card's current status name, or None when the read shows none."""
    body = json.loads(_run(base + ["get", key, "--json", "--fields", "status"], cwd))
    return (((body.get("fields") or {}).get("status") or {}).get("name")) or None


def sync_ticket(cfg, cwd, event, text, check=False, forward=False):
    """Print what was done. Never raises: a tracker that refuses never stops a task.
    check: write nothing to the tracker, only say whether the event is due (SYNC: DUE) or off (SYNC: OFF).
    forward: a card someone moved on since TEMPO's own last move is left alone, and so is one that cannot be read."""
    key, tr = find_ticket(cfg, text)
    if not key:
        return ["SYNC: OFF (no ticket in the request)"]
    sync = tr.get("sync") or {}
    status = sync.get(event)
    if not sync or not (status or (event == "start" and sync.get("assign"))):
        return [f"SYNC: OFF ({tr['type']} {key}: nothing set for {event})"]
    if check:
        return [f"SYNC: DUE ({tr['type']} {key}: {event})"]
    out = []
    if tr["type"] == "jira":
        atl = atl_script()
        if not atl:
            return [f"WARN: {key} not synced: atlassian-multi is not installed (claude plugin install atlassian-multi@jorgelrj-skills)"]
        base = [sys.executable, str(atl), "jira"]
        assign = lambda: _run(base + ["assign", key, "me"], cwd)
        move = lambda: _run(base + ["move", key, status], cwd)
        current = lambda: jira_status(base, key, cwd)
    else:
        assign = lambda: _run(["gh", "issue", "edit", key, "--add-assignee", "@me"], cwd)
        project = sync.get("project")
        move = lambda: github_move(cwd, key, project, status) if project else None
        current = lambda: github_status(cwd, key, project) if project else None
    if event == "start" and sync.get("assign"):
        try:
            assign(); out.append(f"ASSIGNED: {key} to you")
        except Exception as e:
            out.append(f"WARN: assigning {key} failed: {e}")
    if status:
        if tr["type"] == "github" and not sync.get("project"):
            out.append(f"WARN: {key} not moved: sync.project names no GitHub Projects board")
        else:
            try:
                now = current()  # a card already in the status is left alone: the move would find no transition
            except Exception as e:
                now = None  # unreadable: try the move as before
                if forward:
                    return [*out, f"WARN: {key} not moved: its status could not be read: {e}"]
            if isinstance(now, str) and now.strip().lower() == status.lower():
                out.append(f"SYNC: OK (already in {status})")
                return out
            if forward:
                was = str(now or "").strip().lower()
                ours = {str(sync[e]).lower() for e in ("start", "pr") if sync.get(e)}
                if was not in ours if ours else was in JIRA_CLOSED:
                    return [*out, f"SYNC: LEFT ({key} is in {now or 'no status'}, not where TEMPO put it)"]
            try:
                move(); out.append(f"MOVED: {key} -> {status}")
            except Exception as e:
                hint = " (gh needs the project scope: gh auth refresh -s project)" if "scope" in str(e) else ""
                out.append(f"WARN: moving {key} to {status} failed: {e}{hint}")
    return out


STATE_SCRIPT = CONFIG_DIR.parent / "orchestrator" / "scripts" / "tempo_state.py"


def state_command(*args):
    """Run tempo_state.py, which alone opens the store: this script may be on a Python that must not (uv picks it).
    It never starts the import of old files."""
    return subprocess.run([sys.executable, str(STATE_SCRIPT), "--no-import", *map(str, args)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60)


def not_imported(r):
    """The `NOT IMPORTED:` line of a tempo_state.py command that exited 4 because old files wait, else None."""
    lines = (r.stdout + r.stderr).splitlines() if r.returncode == 4 else []
    return next((x for x in lines if x.startswith("NOT IMPORTED:")), None)


def sync_gate(task, what):
    """What `sync` and `ticket-comment` say instead of writing to the ticket, or None to go on (orchestrator 1.0.12):
    (`<what>: OFF (--no-sync)`, True) for a task that holds the choice, (a WARN: line, False) for a state that cannot
    be read. No task, and old files not imported yet, go on."""
    try:
        r = state_command("show", task, "--json")
        if r.returncode == 4 or (r.returncode and "is not a task" in r.stderr):
            return None
        if r.returncode:
            raise RuntimeError(((r.stderr or r.stdout).strip().splitlines() or [f"exit {r.returncode}"])[-1])
        return (f"{what}: OFF (--no-sync)", True) if json.loads(r.stdout).get("no_sync") else None
    except Exception as e:
        return f"WARN: nothing written to the ticket: the state of {task} could not be read: {' '.join(str(e).split())}", False


def record_sync(task, event, lines):
    """Record in the task's state that the event's sync ran, whatever it printed: tempo_state.py refuses BUILD,
    SLICES and REPOS to a task with no parent while a due start sync is unrecorded (orchestrator 1.9.1). Returns (the
    exit code of the command, the line to print)."""
    r = state_command("synced", task, event, "--result", "; ".join(lines))
    waits = not_imported(r)
    if waits:
        return 4, waits
    if r.returncode:
        why = (r.stderr or r.stdout).strip().splitlines() or [f"exit {r.returncode}"]
        return 0, f"WARN: the {event} sync ran but was not recorded in {task}: {why[-1]}"
    return 0, f"RECORDED: {event} sync in {Path(task).as_posix()}"


# ---------- claiming the tickets of a batch, and handing them back (#282) ----------

class JiraCard:
    """One Jira card, as claim and unclaim read and write it."""

    def __init__(self, key, cwd, sync=None):
        atl = atl_script()
        if not atl:
            raise RuntimeError(ATL_MISSING)
        self.base, self.key, self.cwd = [sys.executable, str(atl), "jira"], key, cwd
        self.to = (sync or {}).get("start")

    def read(self):
        """status, waits (it is still to do: True, False, or None when the status says neither), done, assigned (name
        or None), subtasks."""
        f = json.loads(_run(self.base + ["get", self.key, "--json", "--fields", "status,assignee,subtasks"], self.cwd)).get("fields") or {}
        st = f.get("status") or {}
        who = f.get("assignee") or {}
        cat = JIRA_CATEGORY.get(((st.get("statusCategory") or {}).get("key") or "").lower())
        return {"status": st.get("name"), "waits": None if cat is None else cat == "todo", "done": cat == "done",
                "assigned": (who.get("displayName") or who.get("accountId") or "someone") if who else None,
                "subtasks": [s["key"] for s in f.get("subtasks") or [] if s.get("key")]}

    def mine(self):
        got = json.loads(_run(self.base + ["search", f"key = {self.key} AND assignee = currentUser()", "-n", "1",
                                           "-p", self.key.rsplit("-", 1)[0], "--fields", "status", "--json"], self.cwd))
        return bool(got.get("issues") if isinstance(got, dict) else got)

    def assign(self, me):
        _run(self.base + ["assign", self.key, "me" if me else "none"], self.cwd)

    def move(self, status):
        _run(self.base + ["move", self.key, status], self.cwd)


@functools.lru_cache(maxsize=None)
def board(cwd, project):
    """(issue url -> Status, the Status options left to right) of a Projects board, read once per run."""
    owner, num = project.rsplit("/", 1)
    items = json.loads(_run(["gh", "project", "item-list", num, "--owner", owner, "--format", "json", "--limit", "1000"], cwd))["items"]
    fields = json.loads(_run(["gh", "project", "field-list", num, "--owner", owner, "--format", "json", "--limit", "100"], cwd))["fields"]
    names = next(([o["name"].lower() for o in f["options"]] for f in fields if f.get("name") == "Status" and f.get("options")), [])
    return {(i.get("content") or {}).get("url"): i.get("status") or None for i in items}, names, len(items) >= 1000


class GithubCard:
    """One GitHub issue and its item on the Projects board `project`, the same way."""

    def __init__(self, key, cwd, sync=None):
        self.key, self.cwd = key.lstrip("#"), cwd
        self.to, self.project = (sync or {}).get("start"), (sync or {}).get("project")

    def read(self):
        d = json.loads(_run(["gh", "issue", "view", self.key, "--json", "state,assignees,url"], self.cwd))
        done, status = (d.get("state") or "").upper() == "CLOSED", None
        waits = not done
        if waits and self.to and self.project:
            cards, names, cut = board(self.cwd, self.project)
            if cut and d.get("url") not in cards:
                raise RuntimeError(f"it is not among the first {len(cards)} cards of {self.project}, so its status is not known")
            status = cards.get(d.get("url"))
            at, to = (status or "").lower(), self.to.lower()
            if status:  # left of the start column? None when the board does not say
                waits = names.index(at) < names.index(to) if at in names and to in names else None
        return {"status": status, "waits": waits, "done": done,
                "assigned": ", ".join(a.get("login") or "someone" for a in d.get("assignees") or []) or None,
                "subtasks": self.subtasks()}

    def subtasks(self):
        try:
            subs = json.loads(_run(["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{self.key}/sub_issues?per_page=100"], self.cwd))
            here = json.loads(_run(["gh", "repo", "view", "--json", "nameWithOwner"], self.cwd))["nameWithOwner"].lower() if subs else ""
            return [str(s["number"]) for s in subs if (s.get("repository_url") or "").lower().endswith("/" + here)]
        except (RuntimeError, ValueError, KeyError, TypeError):
            return []  # a host with no sub-issues

    def mine(self):
        me = _run(["gh", "api", "user", "-q", ".login"], self.cwd).strip().lower()
        d = json.loads(_run(["gh", "issue", "view", self.key, "--json", "assignees"], self.cwd))
        return bool(me) and me in [(a.get("login") or "").lower() for a in d.get("assignees") or []]

    def assign(self, me):
        _run(["gh", "issue", "edit", self.key, "--add-assignee" if me else "--remove-assignee", "@me"], self.cwd)

    def move(self, status):
        if not self.project:
            raise RuntimeError("sync.project names no GitHub Projects board")
        github_move(self.cwd, self.key, self.project, status)


CARDS = {"jira": JiraCard, "github": GithubCard}


class ClaimsUnreadable(RuntimeError):
    """The claim records cannot be read or written. `code`: the exit code of the command."""

    def __init__(self, line, code=1):
        super().__init__(line)
        self.code = code


def claims_command(*args, held=None, stdin=None):
    """A private command of tempo_state.py for the claim records, which are in the store. `held`: an exit code that is
    an answer. Raises ClaimsUnreadable for any other failure."""
    r = subprocess.run([sys.executable, str(STATE_SCRIPT), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60, **({"input": stdin} if stdin else {"stdin": subprocess.DEVNULL}))
    waits = not_imported(r)
    if waits:
        raise ClaimsUnreadable(waits, 4)
    if r.returncode not in (0, held):
        why = (r.stderr or r.stdout).strip().splitlines() or [f"exit {r.returncode}"]
        raise ClaimsUnreadable(f"the claim records cannot be read: {why[-1]}")
    return r


class ClaimRecord:
    """The claims of one worker or campaign: card key -> what claiming it changed. One claim or unclaim at a time has
    them (a lease held until the process ends; a dead holder's can be taken)."""

    def __init__(self, record):
        self.record, self.lock = str(record), threading.Lock()
        lease = [f"claims:{self.record}", "--pid", str(os.getpid())]
        while claims_command("_lease", "take", *lease, held=1).returncode:
            time.sleep(0.5)
        atexit.register(claims_command, "_lease", "release", *lease)
        self.cards = json.loads(claims_command("_claims", "get", self.record).stdout)

    def put(self, key, entry):
        with self.lock:
            claims_command("_claims", "put", self.record, key, stdin=json.dumps(entry))
            if entry is None:
                self.cards.pop(key, None)
            else:
                self.cards[key] = entry


def in_parallel(fn, items):
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return [line for lines in pool.map(fn, items) for line in lines]


def why_not(e):
    return " ".join(str(e).split()) or type(e).__name__


def claim_tickets(cfg, cwd, items, record, apart=()):
    """Claim each item's ticket and its sub-tasks: assign it to the signed-in account and move it to sync.start, as the
    tracker's `sync:` allows. Only a card that is still to do and not someone else's. items: [(label, text)]. Never
    raises for a tracker's answer: a card that cannot be claimed is a WARN line. apart: texts whose tickets are items
    of their own that this call does not claim (a plan node, a skipped one): never taken as another's sub-task."""
    rec, tops = ClaimRecord(record), []
    seen, others = set(), {(find_ticket(cfg, t)[0] or "").lstrip("#") for t in apart}
    for label, text in items:
        key, tr = find_ticket(cfg, text)
        sync = (tr or {}).get("sync") or {}
        if key and tr["type"] in CARDS and (sync.get("start") or sync.get("assign")) and key.lstrip("#") not in seen:
            seen.add(key.lstrip("#"))
            tops.append((label, key.lstrip("#"), tr["type"], sync))
            held = rec.cards.get(key.lstrip("#"))
            if held and held.get("item") != label:  # claimed as a sub-task before: it is an item of its own now
                rec.put(key.lstrip("#"), {**held, "item": label})
    children, left = [], []

    def one(card_of):
        label, key, kind, sync = card_of
        to, entry = sync.get("start"), None
        out = []
        try:
            card = CARDS[kind](key, cwd, sync)
            now = card.read()
            if card_of in tops:
                children.extend((label, k, kind, sync) for k in now["subtasks"])
            if now["done"]:
                left.append(key)
                return []
            mine = bool(now["assigned"]) and card.mine()
            if now["assigned"] and not mine:
                at = f" and is {now['status']}" if now["waits"] is False else ""
                return [f"WARN: {key} not claimed: it is assigned to {now['assigned']}{at}"]
            if now["waits"] is None:
                return [f"WARN: {key} not claimed: its status {now['status'] or '?'} does not say whether it is still to do"]
            if not now["waits"]:
                left.append(key)
                return []
            before = rec.cards.get(key)
            give, go = bool(sync.get("assign")) and not mine, bool(to) and (now["status"] or "").lower() != to.lower()
            if not give and not go:
                left.append(key)
                return []
            entry = {"item": label, "tracker": kind, "project": sync.get("project"), "from": now["status"],
                     "to": to if go else None, "assigned": give or bool(mine and (before or {}).get("assigned"))}
            rec.put(key, entry)  # before the first write: a claim cut short can still be handed back
            did = []
            if give:
                try:
                    card.assign(True)
                    did.append("assigned to you")
                except Exception as e:
                    entry["assigned"] = False
                    out.append(f"WARN: assigning {key} failed: {why_not(e)}")
            if go:
                try:
                    card.move(to)
                    if kind == "jira":  # `start` may name the transition: keep the status it led to
                        try:
                            entry["to"] = card.read()["status"] or to
                        except Exception:
                            pass
                    did.insert(0, f"{now['status'] or 'no status'} -> {entry['to']}")
                except Exception as e:
                    entry["to"] = None
                    out.append(f"WARN: moving {key} to {to} failed: {why_not(e)}")
            rec.put(key, entry if did or entry["assigned"] else before)
            if did:
                out.insert(0, f"CLAIMED: {key} {', '.join(did)}")
            return out
        except Exception as e:
            return out + [f"WARN: {key} not claimed: {why_not(e)}"]
    lines = in_parallel(one, tops)
    kids = {}
    for c in children:
        if c[1].lstrip("#") not in seen | others:
            kids.setdefault(c[1], c)
    lines += in_parallel(one, list(kids.values()))
    if left:
        lines.append(f"LEFT: {', '.join(sorted(left))} (already under way or done)")
    return lines or ["CLAIM: OFF (no ticket whose tracker sets sync.start or sync.assign)"]


def unclaim_tickets(cwd, record, labels=None):
    """Hand back what claim_tickets changed: the status it had and no assignee, each only where the card still is as
    the claim left it. labels: only these items' cards."""
    rec = ClaimRecord(record)
    todo = [(k, e) for k, e in rec.cards.items() if labels is None or e.get("item") in labels]

    def one(pair):
        key, e = pair
        try:
            card = CARDS[e["tracker"]](key, cwd, {"start": e.get("to"), "project": e.get("project")})
            did, out = [], []
            if e.get("to"):
                now = card.read()["status"] or ""
                if now.lower() == (e.get("from") or "").lower():
                    pass  # the claim was cut short before the move
                elif now.lower() != e["to"].lower():
                    rec.put(key, None)
                    return [f"LEFT: {key} is {now or 'without a status'} now, not {e['to']}"]
                elif e.get("from"):
                    card.move(e["from"])
                    did.append(f"{e['to']} -> {e['from']}")
                else:
                    out.append(f"WARN: {key} stays {e['to']}: it had no status before; move it by hand")
                rec.put(key, {**e, "to": None})  # a second try has only the assignee left
            if e.get("assigned") and card.mine():
                card.assign(False)
                did.append("unassigned")
            rec.put(key, None)
            return ([f"UNCLAIMED: {key} {', '.join(did)}"] if did else []) + out
        except Exception as x:
            return [f"WARN: {key} not handed back: {why_not(x)}"]
    return in_parallel(one, todo) or ["UNCLAIM: nothing claimed"]


# ---------- what is new on a ticket, and the QA summary on it (#272) ----------

CARD_MARK = "<!-- qa-card "
OUR_COMMENT = ("<!-- qa-evidence ", "<!-- agent-reply -->", CARD_MARK)


def ticket_parts(cfg, cwd, key):
    """(key, tracker, description, comments [{id, author, when, body, url}]) read from the tracker. Raises RuntimeError with why."""
    found, tr = find_ticket(cfg, key.strip())
    if not found:
        found, tr = find_ticket(cfg, "#" + key.strip().lstrip("#"))
    if (not found or tr["type"] == "none") and JIRA_KEY.fullmatch(key.strip().upper()):
        found, tr = key.strip().upper(), {"type": "jira"}
    if not found:
        raise RuntimeError(f"{key} matches no tracker's ticket_pattern (task.trackers)")
    if tr["type"] == "github":
        n = found.lstrip("#")
        issue = json.loads(_run(["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{n}"], cwd))
        out, dec, i, raw = _run(["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{n}/comments", "--paginate"], cwd).strip(), json.JSONDecoder(), 0, []
        while i < len(out):  # one JSON array per page, back to back
            page, i = dec.raw_decode(out, i)
            raw += page
            while i < len(out) and out[i].isspace():
                i += 1
        return found, tr, issue.get("body") or "", [
            {"id": str(c.get("id")), "author": (c.get("user") or {}).get("login") or "?", "body": c.get("body") or "",
             "when": utc_time(c.get("updated_at") or c.get("created_at")), "url": c.get("html_url") or ""} for c in raw]
    if tr["type"] == "jira":
        atl = atl_script()
        if not atl:
            raise RuntimeError("atlassian-multi is not installed (claude plugin install atlassian-multi@jorgelrj-skills)")
        f = json.loads(_run([sys.executable, str(atl), "jira", "get", found, "--json", "--fields", "description,comment"], cwd)).get("fields") or {}
        return found, tr, f.get("description") or "", [
            {"id": str(c.get("id")), "author": (c.get("author") or {}).get("displayName") or "?", "body": c.get("body") or "",
             "when": utc_time(c.get("updated") or c.get("created")), "url": ""} for c in (f.get("comment") or {}).get("comments") or []]
    raise RuntimeError(f"no reader for tracker type {tr['type']}")


def utc_time(t):
    """An ISO time (Jira's `+0000` too) as YYYY-MM-DDTHH:MM:SSZ, so times compare as strings; '' when unreadable."""
    t = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", re.sub(r"\.\d+", "", str(t or "").strip()).replace("Z", "+00:00"))
    try:
        d = datetime.datetime.fromisoformat(t)
    except ValueError:
        return ""
    return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ticket_memory(task):
    try:
        return json.loads((Path(task) / "ticket.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_ticket_memory(task, mem):
    p = Path(task) / "ticket.json"
    tmp = p.with_name(f".ticket.json.{os.getpid()}")
    tmp.write_text(json.dumps(mem, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def seen_map(comments):
    return {c["id"]: c["when"] for c in comments}


def posted_ids(task):
    """The ids of the QA summaries every task of this `.tempo/` posted: another task's is no news either."""
    out = set()
    for p in Path(task).resolve().parent.glob("*/ticket.json"):
        try:
            out.update(json.loads(p.read_text(encoding="utf-8")).get("posted_ids") or [])
        except (OSError, ValueError, AttributeError):
            pass
    return out


def ticket_news(cfg, cwd, key, task, start=False, ack=False):
    """(exit code, text): see the usage above."""
    if not Path(task).is_dir():
        return 1, f"TICKET-NEWS: FAILED no task folder {task}"
    try:
        mem = ticket_memory(task)
        if start and mem.get("read_at"):
            return 0, f"SNAPSHOT: PRESENT {mem['read_at']}"
        if ack:
            if not mem.get("seen"):
                return 1, "TICKET-NEWS: FAILED nothing to ack: run ticket-news first"
            mem.update(mem.pop("seen"))
            save_ticket_memory(task, mem)
            return 0, f"TICKET-NEWS: ACKED {mem['read_at']}"
        at = utc_time(datetime.datetime.now(datetime.timezone.utc).isoformat())  # before the read: nothing falls between
        found, _, text, comments = ticket_parts(cfg, cwd, key)
        if start:
            save_ticket_memory(task, {**mem, "key": found, "read_at": at, "description": text, "comments": seen_map(comments)})
            return 0, f"SNAPSHOT: {Path(task).as_posix()}/ticket.json"
        since = mem.get("read_at")
        if not since:
            shown = state_command("show", task, "--json")
            waits = not_imported(shown)
            if waits:
                return 4, waits
            if shown.returncode:
                why = (shown.stderr or shown.stdout).strip().splitlines() or [f"exit {shown.returncode}"]
                raise RuntimeError(why[-1])
            state = json.loads(shown.stdout)
            since = utc_time(datetime.datetime.fromisoformat(str(state.get("started"))).astimezone().isoformat())
        before = mem.get("comments")
        mem["seen"] = {"read_at": at, "description": text, "comments": seen_map(comments)}
        save_ticket_memory(task, mem)
    except Exception as e:
        return 2, f"TICKET-NEWS: FAILED {key}: {' '.join(str(e).split()) or type(e).__name__}"
    # by id and edit time, so this machine's clock decides nothing; with no snapshot the start time has to
    mine = posted_ids(task)
    new = [c for c in comments if (c["when"] >= since if before is None else before.get(c["id"]) != c["when"])
           and c["id"] not in mine and not any(m in c["body"] for m in OUR_COMMENT)]
    old = mem.get("description")
    changed = old is not None and old.strip() != text.strip()
    tail = "" if old is not None else "\nDESCRIPTION: not compared (no snapshot from the task's start)"
    if not new and not changed:
        return 0, f"TICKET-NEWS: NONE since {since}{tail}"
    out = [f"TICKET-NEWS: {len(new) + changed} since {since}{tail}"]
    if changed:
        out += ["DESCRIPTION: changed", *difflib.unified_diff(old.splitlines(), text.splitlines(), "at the task's start", "now", lineterm="", n=1)]
    for c in new:
        out += [f"--- {c['author']} @ {c['when']} {c['url']}".rstrip(), c["body"].strip()]
    return 0, "\n".join(out)


def ticket_comment(cfg, cwd, key, task, body_file):
    """One TICKET-COMMENT or WARN line. Never raises: a tracker that refuses never stops a task."""
    try:
        found, tr = find_ticket(cfg, key.strip())
        if not found:
            found, tr = find_ticket(cfg, "#" + key.strip().lstrip("#"))
        if not found or not (tr.get("sync") or {}).get("qa_comment"):
            return f"TICKET-COMMENT: OFF ({found or key}: no tracker with sync.qa_comment: true)"
        body = Path(body_file).resolve()
        text = body.read_text(encoding="utf-8")
        if not text.strip():
            return f"WARN: nothing posted on {found}: {body_file} is empty"
        mem, digest = ticket_memory(task), hashlib.sha256(text.encode()).hexdigest()
        if digest in mem.get("posted", {}):
            return f"TICKET-COMMENT: ALREADY {mem['posted'][digest]}"
        mark = f"{CARD_MARK}{digest[:16]} -->"
        # an earlier call can have posted it and still failed (a timeout, a 502): look before posting
        plain = " ".join(text.split())
        for c in ticket_parts(cfg, cwd, found)[3]:
            if mark in c["body"] or " ".join(c["body"].split()) == plain:
                mem.setdefault("posted", {})[digest] = c["url"] or f"{found} (comment {c['id']})"
                mem.setdefault("posted_ids", []).append(c["id"])
                save_ticket_memory(task, mem)
                return f"TICKET-COMMENT: ALREADY {mem['posted'][digest]}"
        if tr["type"] == "github":
            with tempfile.TemporaryDirectory() as t:
                marked = Path(t) / "body.md"
                marked.write_text(f"{mark}\n{text}", encoding="utf-8")
                where = _run(["gh", "issue", "comment", found.lstrip("#"), "--body-file", str(marked)], cwd).strip()
            cid = re.search(r"issuecomment-(\d+)", where)
        else:
            atl = atl_script()
            if not atl:
                return f"WARN: nothing posted on {found}: atlassian-multi is not installed (claude plugin install atlassian-multi@jorgelrj-skills)"
            said = _run([sys.executable, str(atl), "jira", "comment", found, f"@{body}"], cwd).strip()
            cid, url = re.search(r"\(id (\d+)\)", said), re.search(r"https?://\S+", said)
            where = url[0] if url else said
        mem.setdefault("posted", {})[digest] = where
        if cid:
            mem.setdefault("posted_ids", []).append(cid[1])
        save_ticket_memory(task, mem)
        return f"TICKET-COMMENT: POSTED {where}"
    except Exception as e:
        return f"WARN: commenting on {key} failed: {' '.join(str(e).split()) or type(e).__name__}"


def ci_rules(cfg):
    pr = cfg.get("pr") or {}
    return {k: pr.get(k) for k in ("ignored_checks", "required_checks", "reviewers", "reviewer_wait_minutes", "open_findings") if pr.get(k) is not None}


# ---------- listing a source's tickets (tickets, for /tempo:campaign) ----------

TICKET_FIELDS = "summary,status,issuetype,parent,subtasks,issuelinks,description,labels,priority"
NOT_DONE = "statusCategory != Done"
ORDER_BY = re.compile(r"\s+ORDER\s+BY\s+", re.I)
JIRA_CATEGORY = {"new": "todo", "indeterminate": "in-progress", "done": "done"}
ATL_MISSING = "atlassian-multi is not installed. Fix: claude plugin install atlassian-multi@jorgelrj-skills, then atl init"


class TicketsError(Exception):
    """A source that cannot be read: the line after `TICKETS: FAILED`, and the exit code (2)."""


def adf_text(node):
    """Plain text of an Atlassian Document Format body (API v3); a string passes through."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_text(n) for n in node)
    if not isinstance(node, dict):
        return str(node)
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "hardBreak":
        return "\n"
    inner = adf_text(node.get("content") or [])
    return inner + "\n" if node.get("type") in ("paragraph", "heading", "listItem", "codeBlock") else inner


def with_filter(jql, done):
    """The JQL with the not-Done filter before its ORDER BY (unless done tickets are wanted), and order."""
    parts = ORDER_BY.split(jql.strip(), maxsplit=1)
    where, order = parts[0].strip(), (" ORDER BY " + parts[1].strip()) if len(parts) > 1 else ""
    if not done:
        where = f"({where}) AND {NOT_DONE}" if where else NOT_DONE
    return where + order


def jira_ticket(issue):
    """One Jira issue (search or agile API JSON) as a campaign ticket."""
    f = issue.get("fields") or {}
    name = lambda v: (v or {}).get("name") if isinstance(v, dict) else v
    status = f.get("status") or {}
    cat = ((status.get("statusCategory") or {}).get("key") or "").lower()
    site = re.match(r"https?://[^/]+", issue.get("self") or "")
    links = []
    for ln in f.get("issuelinks") or []:
        t = ln.get("type") or {}
        if ln.get("outwardIssue"):
            rel, other = t.get("outward") or t.get("name") or "", ln["outwardIssue"]
        elif ln.get("inwardIssue"):
            rel, other = t.get("inward") or t.get("name") or "", ln["inwardIssue"]
        else:
            continue
        r = rel.strip().lower()
        kind = "blocks" if r == "blocks" else "blocked_by" if r == "is blocked by" else "other"
        links.append({"kind": kind, "rel": rel, "key": other.get("key")})
    return {"key": issue.get("key"), "tracker": "jira", "title": f.get("summary") or "",
            "type": name(f.get("issuetype")) or "", "status": name(status) or "",
            "status_category": JIRA_CATEGORY.get(cat, "?"),
            "url": f"{site.group(0)}/browse/{issue.get('key')}" if site else "",
            "parent": (f.get("parent") or {}).get("key"),
            "subtasks": [s.get("key") for s in f.get("subtasks") or [] if s.get("key")],
            "links": links, "labels": list(f.get("labels") or []), "priority": name(f.get("priority")),
            "description": adf_text(f.get("description")).strip("\n")}


def atl_json(args, cwd):
    atl = atl_script()
    if not atl:
        raise TicketsError(ATL_MISSING)
    try:
        out = _run([sys.executable, str(atl), *args], cwd)
    except Exception as e:
        raise TicketsError(f"{e}. Fix: atl doctor")
    try:
        return json.loads(out)
    except ValueError:
        raise TicketsError(f"atl printed no JSON ({out.strip()[:80] or 'nothing'}). Fix: atl doctor")


def jira_search(jql, project, account, limit, cwd):
    """(issues, more): one more than the limit is asked for, so `more` says whether the limit cut the list."""
    args = ["jira", "search", jql]
    if project:
        args += ["-p", project]
    args += ["-n", str(limit + 1), "--fields", TICKET_FIELDS, "--json"]
    if account:
        args += ["-a", account]
    issues = atl_json(args, cwd)
    issues = issues.get("issues", []) if isinstance(issues, dict) else issues
    return issues[:limit], len(issues) > limit


def jira_board(board, done, account, limit, cwd):
    issues, total, start = [], 0, 0
    while len(issues) < limit:
        args = ["api", "GET", f"/rest/agile/1.0/board/{board}/issue", "--param", f"fields={TICKET_FIELDS}",
                "--param", "maxResults=50", "--param", f"startAt={start}"]
        if not done:
            args += ["--param", f"jql={NOT_DONE}"]
        if account:
            args += ["-a", account]
        page = atl_json(args + ["--json"], cwd)
        got = page.get("issues") or []
        issues += got
        total = page.get("total", len(issues))
        start += len(got)
        if not got or start >= total:
            break
    return issues[:limit], max(total, len(issues)) > limit


GH_FIELDS = "number,title,body,labels,state,url"
GH_URL = re.compile(r"https?://[^/]+/([^/]+)/([^/]+)/issues/(\d+)")


def gh_json(cmd, cwd):
    try:
        return json.loads(_run(["gh", *cmd], cwd) or "null")
    except FileNotFoundError:
        raise TicketsError("gh is not installed. Fix: install the GitHub CLI, then gh auth login")
    except Exception as e:
        raise TicketsError(f"{e}. Fix: gh auth status")


def gh_list_quiet(cmd, cwd):
    """An optional endpoint (sub-issues, dependencies): a 404 or an old GHES gives [], never an error."""
    try:
        out = json.loads(_run(["gh", *cmd], cwd) or "[]")
        return out if isinstance(out, list) else []
    except Exception:
        return []


def gh_tickets(issues, home, cwd):
    """GitHub issues (gh --json) as campaign tickets, with sub-issues and blocked-by read per issue.
    home: the --repo checkout's owner/repo; its issues are keyed #n, others owner/repo#n."""
    def ref(url, number=None):
        m = GH_URL.match(url or "")
        return (m.group(1), m.group(2), int(m.group(3))) if m else (None, None, number)

    def key(owner, repo, n):
        slug = f"{owner}/{repo}" if owner else None
        return f"#{n}" if not slug or (home and slug.lower() == home.lower()) else f"{slug}#{n}"

    out = []
    for i in issues:
        owner, repo, n = ref(i.get("url"), i.get("number"))
        state = (i.get("state") or "").upper()
        t = {"key": key(owner, repo, n), "tracker": "github", "title": i.get("title") or "", "type": "issue",
             "status": state, "status_category": "done" if state == "CLOSED" else "todo" if state == "OPEN" else "?",
             "url": i.get("url") or "", "parent": None, "subtasks": [], "links": [],
             "labels": [lb.get("name") if isinstance(lb, dict) else lb for lb in i.get("labels") or []],
             "priority": None, "description": i.get("body") or ""}
        if owner:
            base = f"repos/{owner}/{repo}/issues/{n}"
            t["subtasks"] = [key(*ref(s.get("html_url"), s.get("number"))) for s in gh_list_quiet(["api", f"{base}/sub_issues"], cwd)]
            t["links"] = [{"kind": "blocked_by", "rel": "is blocked by", "key": key(*ref(b.get("html_url"), b.get("number")))}
                          for b in gh_list_quiet(["api", f"{base}/dependencies/blocked_by"], cwd)]
        out.append(t)
    by_key = {t["key"]: t for t in out}
    for t in out:
        for s in t["subtasks"]:
            if s in by_key and not by_key[s]["parent"]:
                by_key[s]["parent"] = t["key"]
        for ln in t["links"]:
            other = by_key.get(ln["key"])
            if other and not any(x["key"] == t["key"] and x["kind"] == "blocks" for x in other["links"]):
                other["links"].append({"kind": "blocks", "rel": "blocks", "key": t["key"]})
    return out


def list_tickets(a, cwd):
    """(tickets, more, source words) for the one source a names. Raises TicketsError."""
    done, limit, acct = a.all, a.limit, a.account
    if a.jql is not None:
        issues, more = jira_search(with_filter(a.jql, done), a.project, acct, limit, cwd)
        return [jira_ticket(i) for i in issues], more, f"jira jql {a.jql}"
    if a.epic:
        jql = with_filter(f"parent = {a.epic} ORDER BY rank", done)
        issues, more = jira_search(jql, a.epic.rsplit("-", 1)[0], acct, limit, cwd)
        return [jira_ticket(i) for i in issues], more, f"jira epic {a.epic}"
    if a.sprint:
        issues, more = jira_search(with_filter(f"sprint = {a.sprint} ORDER BY rank", done), a.project, acct, limit, cwd)
        return [jira_ticket(i) for i in issues], more, f"jira sprint {a.sprint}"
    if a.board:
        issues, more = jira_board(a.board, done, acct, limit, cwd)
        tickets = [jira_ticket(i) for i in issues]
        return [t for t in tickets if done or t["status_category"] != "done"], more, f"jira board {a.board}"
    home = None
    try:
        home = _run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], cwd).strip() or None
    except Exception:
        pass  # not a GitHub checkout: every key carries its owner/repo
    if a.gh_issues is not None:
        cmd = ["issue", "list", "--state", "all" if done else "open", "--limit", str(limit + 1), "--json", GH_FIELDS]
        if a.gh_issues:
            cmd += ["--search", a.gh_issues]
        issues = gh_json(cmd, cwd) or []
        words = "github issues" + (f" {a.gh_issues}" if a.gh_issues else "")
        return gh_tickets(issues[:limit], home, cwd), len(issues) > limit, words
    owner, num = a.gh_project.rsplit("/", 1)
    body = gh_json(["project", "item-list", num, "--owner", owner, "--format", "json", "--limit", str(limit + 1)], cwd) or {}
    items = [it for it in body.get("items") or [] if (it.get("content") or {}).get("type") == "Issue"]
    issues = []
    for it in items:
        c = it["content"]
        m = GH_URL.match(c.get("url") or "")
        slug = f"{m.group(1)}/{m.group(2)}" if m else c.get("repository")
        issue = gh_json(["issue", "view", str(c.get("number")), "--repo", slug, "--json", GH_FIELDS], cwd)
        if not done and ((issue.get("state") or "").upper() == "CLOSED" or str(it.get("status") or "").lower() == "done"):
            continue
        issues.append(issue)
    more = len(issues) > limit or (body.get("totalCount") or 0) > len(body.get("items") or [])
    return gh_tickets(issues[:limit], home, cwd), more, f"github project {a.gh_project}"


def tickets_usage(a):
    """Why the tickets flags are wrong, or None."""
    given = [f for f, v in (("--jql", a.jql), ("--epic", a.epic), ("--sprint", a.sprint), ("--board", a.board),
                            ("--gh-issues", a.gh_issues), ("--gh-project", a.gh_project)) if v is not None]
    if len(given) != 1:
        return ("give exactly one source: --jql, --epic, --sprint, --board, --gh-issues or --gh-project"
                + (f" (got {', '.join(given)})" if given else ""))
    if a.project and given[0] not in ("--jql", "--sprint"):
        return f"--project goes with --jql or --sprint, not {given[0]}"
    if a.epic is not None and not JIRA_KEY.fullmatch(a.epic):
        return f"--epic takes a Jira key like AV-100, not {a.epic!r}"
    for flag, v in (("--sprint", a.sprint), ("--board", a.board)):
        if v is not None and not v.isdigit():
            return f"{flag} takes a number, not {v!r}"
    if a.gh_project is not None and not re.fullmatch(r"[^/\s]+/\d+", a.gh_project):
        return f"--gh-project takes OWNER/NUMBER, not {a.gh_project!r}"
    if a.jql is not None and not a.jql.strip():
        return "--jql is empty"
    if a.limit < 1:
        return "--limit must be 1 or more"
    return None


def tickets_lines(tickets, more, words, limit):
    out = []
    for t in tickets:
        ks = lambda xs: ",".join(xs) or "-"
        kind = lambda k: [ln["key"] for ln in t["links"] if ln["kind"] == k]
        title = " ".join((t["title"] or "").split())
        out.append(f"TICKET: {t['key']}\t{t['type'] or '-'}\t{t['status'] or '-'}\t{title}\tparent={t['parent'] or '-'}"
                   f"\tsubtasks={ks(t['subtasks'])}\tblocks={ks(kind('blocks'))}\tblocked_by={ks(kind('blocked_by'))}")
    out.append(f"TICKETS: {len(tickets)} from {words}")
    if more:
        out.append(f"WARN: more than {limit} tickets; raise --limit")
    return out


# ---------- discovery and merge ----------

def git_root(start):
    try:
        out = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, check=True)
        return Path(out.stdout.strip()).resolve()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def local_file(repo):
    """This machine's override file: the repo's own, else the main checkout's when repo is a linked worktree."""
    if (repo / LOCAL_FILE).is_file():
        return repo / LOCAL_FILE
    try:
        common = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    main = Path(common).parent / LOCAL_FILE
    return main if Path(common).name == ".git" and main.is_file() else None


def find_workspace(start):
    cur = Path(start).resolve()
    for d in [cur, *cur.parents]:
        if (d / WORKSPACE_FILE).is_file():
            return d
    return None


def deep_merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def toolchain_layer(ws, name, seen=None):
    chains = ws.get("toolchains") or {}
    if name not in chains:
        raise ConfigError(f"unknown toolchain '{name}'")
    seen = seen or set()
    if name in seen:
        raise ConfigError(f"toolchain cycle through '{name}'")
    seen.add(name)
    tc = dict(chains[name] or {})
    parent = tc.pop("extends", None)
    base = toolchain_layer(ws, parent, seen) if parent else {}
    return deep_merge(base, tc)


def repo_order(ws):
    repos = ws.get("repos") or {}
    order, state = [], {}

    def visit(n, trail):
        if state.get(n) == 1:
            raise ConfigError("depends_on cycle: " + " -> ".join(trail + [n]))
        if state.get(n) == 2:
            return
        state[n] = 1
        for d in (repos.get(n) or {}).get("depends_on", []) or []:
            if d in repos:
                visit(d, trail + [n])
        state[n] = 2
        order.append(n)

    for n in repos:
        visit(n, [])
    return order


def interpolate(value, ctx, where, errors, warnings=None):
    if isinstance(value, dict):
        return {k: interpolate(v, ctx, f"{where}.{k}" if where else k, errors, warnings) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, ctx, f"{where}[{i}]", errors, warnings) for i, v in enumerate(value)]
    if isinstance(value, str):
        def sub(m):
            key = m.group(1)
            if key.startswith("env:"):
                name = key[4:]
                if re.search(r"(^|\.)env\.", where):
                    return "${" + name + "}"  # inside an env map: left for the shell to expand
                if name not in os.environ:
                    if where.startswith("qa.accounts") and warnings is not None:  # only QA needs it: QA blocks that sign-in
                        warnings.append(f"{where}: environment variable {name} is not set; QA cannot use this account")
                        return m.group(0)
                    errors.append(f"{where}: environment variable {name} is not set")
                    return m.group(0)
                return os.environ[name]
            if ctx.get(key) is None:
                errors.append(f"{where}: ${{{key}}} has no value here")
                return m.group(0)
            return str(ctx[key])
        return INTERP.sub(sub, value)
    return value


def notify_destinations():
    """{file, destinations, errors} for the user notify file: each named Slack destination (the legacy slack block as
    default) with its mode, whether it is on and where its secrets come from. Never a value of a secret."""
    path = notify_file()
    out = {"file": str(path), "destinations": {}, "errors": []}
    if not path.is_file():
        out["errors"].append(f"{path}: no such file")
        return out
    data, err = load_notify_yaml(path)
    errs = [err] if err else validate_notify_file(data, path)
    if errs:  # a file or schema error empties the map
        out["errors"] = errs
        return out
    _, dests = split_notify_file(data, path, {"workspace": None, "repo": None}, out["errors"], [])
    for name, entry in dests.items():  # an unset ${env:NAME} costs that destination its secret, not the others their place
        out["errors"] += [f"{path}: {entry['where']}.{k}: environment variable {n} is not set" for k, n in entry["unset"].items()]
        s = dict(entry["slack"])
        job = dict(s)  # the scheduled job has no variable: every env-referenced key is null there
        for key in ("webhook_url", "bot_token"):
            src = entry["sources"].get(f"slack.{key}", "")
            if src.startswith("envref:") and not os.environ.get(src[7:]):
                s[key] = None
        for key in SLACK_KEYS:
            if entry["sources"].get(f"slack.{key}", "").startswith("envref:"):
                job[key] = None
        mode_of = lambda x: "bot" if x.get("bot_token") and x.get("channel") else "webhook" if x.get("webhook_url") else None
        out["destinations"][name] = {"mode": mode_of(s), "job_mode": mode_of(job), "enabled": s.get("enabled") is not False,
                                     "sources": entry["sources"]}
    return out


def resolve_slack_destination(merged, info, nsrc, upath):
    """After the merge: a repo whose notify.slack.destination names a destination of the user file gets that
    destination's webhook, bot, channel and mention (and its secret sources); enabled is the repo's AND the
    destination's. An unknown name leaves no secret and adds a WARN."""
    slack = (merged.get("notify") or {}).get("slack")
    name = slack.get("destination") if isinstance(slack, dict) else None
    if not name:
        return
    for key in ("webhook_url", "bot_token"):
        nsrc.pop(f"slack.{key}", None)
    entry = info["_slack_destinations"].get(name)
    if entry is None:
        for key in ("webhook_url", "bot_token", "channel"):
            slack[key] = None
        project = info.get("repo") or info.get("workspace") or "this folder"
        info["_notify_warns"].append(f"WARN: notify.slack.destination: no Slack destination '{name}' in {upath}: "
                                     f"nothing is sent to Slack for {project}")
        return
    dest = entry["slack"]
    project = info.get("repo") or info.get("workspace") or "this folder"
    for key in SLACK_KEYS:
        slack[key] = dest.get(key)
    slack["enabled"] = slack.get("enabled") is not False and dest.get("enabled") is not False
    nsrc.update(entry["sources"])
    for key, var in entry.get("unset", {}).items():  # after enabled is merged: the tail follows what still sends
        info["_notify_warns"].append(f"WARN: Slack destination '{name}': {key} comes from ${{env:{var}}}, which is not set: "
                                     f"{unset_tail(merged, project)}")


def user_docs_warning(path):
    return (f"{path}: docs: ignored here; the docs belong to a project, not to a user. "
            "Move the block to .tempo/config.yaml or delete it.")


def drop_user_slack(data, path):
    """Slack belongs to one project (#217), so the user config file must not pick a destination for every repo. Take
    its notify.slack out of data, except enabled: false, which turns Slack off everywhere. Return the warnings."""
    notify = data.get("notify")
    slack = notify.get("slack") if isinstance(notify, dict) else None
    if not isinstance(slack, dict):
        return []
    ignored = sorted(k for k in slack if k != "enabled")
    notify["slack"] = {k: v for k, v in slack.items() if k == "enabled"}
    return [f"{path}: notify.slack.{', notify.slack.'.join(ignored)}: ignored here; Slack is set per project. "
            "Name a destination of notify.yaml in the project's .tempo/config.yaml."] if ignored else []


def resolve(repo_arg):
    """Return (config, info). info lists the files used and warnings."""
    start = Path(repo_arg or ".").resolve()
    repo = git_root(start)
    ws_root = find_workspace(repo or start)
    info = {"repo": str(repo) if repo else None, "workspace": str(ws_root) if ws_root else None,
            "repo_name": None, "files": [str(DEFAULTS_PATH)], "warnings": []}
    errors = []
    nctx = {"workspace": info["workspace"], "repo": info["repo"]}
    nsrc = {}  # secret key -> where it was set last; filled layer by layer, in merge order

    defaults = load_yaml(DEFAULTS_PATH)
    defaults.pop("version", None)
    labeled = [("default", copy.deepcopy(defaults))]  # (file kind, raw layer): `keys` names the file that set a key
    layers_before_tc = [defaults]
    layers_after_tc = []
    doc_layers = []  # (root, docs block); paths in a block are relative to its root
    cpath = user_config_file()  # the user's own settings: over the defaults, under every project file
    if cpath.is_file():
        uf = load_yaml(cpath)
        uf.setdefault("version", 1)  # optional here: the file only overrides
        errors += validate(uf, cpath)
        uf.pop("version", None)
        if uf.pop("docs", None) is not None:
            info["warnings"].append(user_docs_warning(cpath))
        info["warnings"] += drop_user_slack(uf, cpath)
        labeled.append(("user", copy.deepcopy(uf)))
        notify_layer(uf, cpath, nsrc, errors, nctx)
        layers_before_tc.append(uf)
        info["files"].append(str(cpath))
        info["_user_config"] = str(cpath)
    ws = None
    tc_label_at = None  # where the toolchain goes in labeled: after the workspace defaults
    if ws_root:
        wpath = ws_root / WORKSPACE_FILE
        ws = load_yaml(wpath)
        errors += validate(ws, wpath)
        info["files"].append(str(wpath))
        notify_layer(ws.get("defaults"), wpath, nsrc, errors, nctx)
        layers_before_tc.append(ws.get("defaults") or {})
        wdocs = {**((ws.get("defaults") or {}).get("docs") or {}), **(ws.get("docs") or {})}
        labeled.append(("workspace", copy.deepcopy({**(ws.get("defaults") or {}), **({"docs": wdocs} if wdocs else {})})))
        tc_label_at = len(labeled)
        if ws.get("docs"):
            doc_layers.append((ws_root, ws["docs"]))
        if repo and (ws.get("defaults") or {}).get("docs"):  # defaults: apply to each repo, so relative to its root
            doc_layers.append((repo, ws["defaults"]["docs"]))
        if repo:
            for name, entry in (ws.get("repos") or {}).items():
                if (ws_root / entry.get("path", "")).resolve() == repo:
                    info["repo_name"] = name
                    e = {k: v for k, v in entry.items() if k not in ("path", "depends_on", "description", "docs")}
                    notify_layer(e, wpath, nsrc, errors, nctx)
                    if entry.get("docs"):
                        doc_layers.append((repo, entry["docs"]))
                    layers_after_tc.append(e)
                    labeled.append(("workspace", copy.deepcopy({**e, **({"docs": entry["docs"]} if entry.get("docs") else {})})))
                    info["depends_on"] = entry.get("depends_on", []) or []
                    break
            else:
                info["warnings"].append(f"{repo} is not listed under repos: in {wpath}")
    if repo:
        rpath = repo / REPO_FILE
        lpath = repo / LEGACY_FILE
        if rpath.is_file():
            rc = load_yaml(rpath)
            errors += validate(rc, rpath)
            rc.pop("version", None)
            labeled.append(("config", copy.deepcopy(rc)))
            notify_layer(rc, rpath, nsrc, errors, nctx)
            if rc.get("docs"):
                doc_layers.append((repo, rc.pop("docs")))
            layers_after_tc.append(rc)
            info["files"].append(str(rpath))
            if lpath.is_file():
                info["warnings"].append(f"{lpath} is ignored because {rpath} exists; delete it when convenient")
        elif lpath.is_file():
            rc, unmapped = migrate_md(lpath.read_text(encoding="utf-8"))
            rc.pop("version", None)
            labeled.append(("config", copy.deepcopy(rc)))
            layers_after_tc.append(rc)
            info["files"].append(str(lpath) + " (legacy, converted on the fly)")
            info["warnings"].append(f"{lpath} is the legacy format; run `tempo_config.py migrate {lpath} > {rpath}`")
            for u in unmapped:
                info["warnings"].append(f"{lpath}: unmapped line kept out of the config: {u}")
    package = find_package(start, repo) if repo else None
    if package:
        info["package"] = str(package)
        ppath = package / REPO_FILE
        if ppath.is_file():  # a package of a monorepo with its own config: read over the toplevel's
            pc = load_yaml(ppath)
            errors += validate(pc, ppath)
            pc.pop("version", None)
            if isinstance(pc.get("docs"), dict):
                pc["docs"] = package_docs(pc["docs"], package.relative_to(repo).as_posix())
            labeled.append(("config", copy.deepcopy(pc)))
            notify_layer(pc, ppath, nsrc, errors, nctx)
            if pc.get("docs"):
                doc_layers.append((package, pc.pop("docs")))
            layers_after_tc.append(pc)
            info["files"].append(str(ppath))
    upath = notify_file()  # the user's notify file: after the repo layers, before this machine's config.local.yaml
    info["_notify_errors"] = []  # its own list: a typo in an optional notification file stops no other command
    info["_slack_destinations"] = {}  # the user file's named Slack destinations (and its legacy slack block as default)
    info["_notify_warns"] = []  # WARN lines, prefix included, that only notify-settings and check print
    if upath.is_file():
        uc, uerr = load_notify_yaml(upath)
        uerrs = [uerr] if uerr else validate_notify_file(uc, upath)
        usrc, udests, uwarns = dict(nsrc), {}, []
        layer = {}
        if not uerrs:
            rest, udests = split_notify_file(uc, upath, nctx, uerrs, uwarns)
            layer = {"notify": rest}
            notify_layer(layer, upath, usrc, uerrs, nctx)
        if uerrs:  # the layer is left out whole
            info["_notify_errors"] = uerrs
        else:
            nsrc.clear()
            nsrc.update(usrc)
            info["_slack_destinations"] = udests
            info["_notify_warns"] += uwarns
            labeled.append(("local", copy.deepcopy(layer)))
            layers_after_tc.append(layer)
        info["files"].append(str(upath))
        info["_notify_perm"] = notify_perm_warning(upath)
    # the workspace root (no git repo) has its own machine file: the parent reads limits.max_parallel_children there
    mpath = local_file(repo) if repo else ws_root and (ws_root / LOCAL_FILE).is_file() and ws_root / LOCAL_FILE
    if mpath:
        mc = load_yaml(mpath)
        mc.setdefault("version", 1)  # optional here: the file only overrides
        errors += validate(mc, mpath)
        mc.pop("version", None)
        if mc.pop("docs", None) is not None:  # docs are shared, not per machine: ignored, as before 0.42.0
            info["warnings"].append(f"{mpath}: docs: ignored here; the docs are shared, not per machine. "
                                    "Move the block to .tempo/config.yaml or delete it.")
        labeled.append(("local", copy.deepcopy(mc)))
        notify_layer(mc, mpath, nsrc, errors, nctx)
        layers_after_tc.append(mc)
        info["files"].append(str(mpath))
        tracked = subprocess.run(["git", "-C", str(mpath.parents[1]), "ls-files", "--error-unmatch", str(LOCAL_FILE)],
                                 capture_output=True, text=True)
        if tracked.returncode == 0:
            info["warnings"].append(f"{mpath} is committed; it holds one machine's settings, so untrack it (git rm --cached) and ignore it")

    merged = {}
    for layer in layers_before_tc + layers_after_tc:
        merged = deep_merge(merged, layer)
    tc_name = merged.pop("toolchain", None)
    if tc_name:
        if not ws:
            errors.append(f"toolchain '{tc_name}' is set but no workspace file defines toolchains")
        else:
            try:
                tc = toolchain_layer(ws, tc_name)
                labeled.insert(tc_label_at, ("workspace", copy.deepcopy(tc)))  # merge order: after the workspace defaults
                merged = {}
                for layer in layers_before_tc + [tc] + layers_after_tc:
                    merged = deep_merge(merged, layer)
                merged.pop("toolchain", None)
                info["toolchain"] = tc_name
            except ConfigError as e:
                errors.append(str(e))
    if isinstance(merged.setdefault("pr", {}), dict) and isinstance(merged.get("git", {}), dict):  # else: the check names it
        merged["pr"].setdefault("base", merged.get("git", {}).get("base_branch"))
    # one language for what TEMPO writes for the project; commits and PRs follow it unless they set their own.
    # An empty mapping (`commit:` with every line commented out) is a schema error; leave it to the check.
    merged["language"] = merged.get("language") or "en"
    info["_followed"] = set()
    commit = (merged.get("git") or {}).get("commit") if isinstance(merged.get("git"), dict) else None
    for key, block in (("git.commit.language", commit), ("pr.language", merged.get("pr"))):
        if isinstance(block, dict) and not block.get("language"):
            block["language"] = merged["language"]
            info["_followed"].add(key)
    br = (merged.get("git") or {}).get("branch")
    if isinstance(br, str) and "{type}" not in br and br.split("/", 1)[0] in TYPE_OF_PREFIX and "/" in br:
        info["warnings"].append(f"git.branch '{br}' fixes the prefix: bug fixes and chores get '{br.split('/', 1)[0]}/' too. "
                                "Use '{type}/...' (and git.branch_types for words like feature/ or bugfix/).")
    merged["docs"] = merge_docs(doc_layers)
    merged["docs"]["legacy_home"] = False
    if repo and legacy_home(repo):
        default_home(merged["docs"], LEGACY_HOME, True)
    if "adr" not in merged["docs"]["explicit"]:
        info["_followed"].add("docs.adr")  # <home>/adr: it moves with docs.home, so a new home never makes it CHANGED
    if repo:
        errors += adr_home_clash(merged["docs"])
    ctx ={"workspace": info["workspace"], "repo": info["repo"]}
    merged = interpolate(merged, ctx, "", errors, info["warnings"])
    read = {v for e in info["_slack_destinations"].values() for v in e["sources"].values()}
    read |= {v for k, v in nsrc.items() if k.startswith("slack.")}  # a ${env:VAR} the repo's own Slack setting reads
    resolve_slack_destination(merged, info, nsrc, upath)
    named = ((merged.get("notify") or {}).get("slack") or {}).get("destination")
    project = info.get("repo") or info.get("workspace") or "this folder"
    info["_slack_env"] = {}  # key -> variable name of the resolved Slack: the destination's, else the repo's own
    if named:
        dentry = info["_slack_destinations"].get(named)
        for key in SLACK_KEYS:
            src = ((dentry or {}).get("sources") or {}).get(f"slack.{key}", "")
            if src.startswith("envref:"):
                info["_slack_env"][key] = src[7:]
    else:
        for key in SLACK_KEYS:
            if nsrc.get(f"unset.slack.{key}"):
                info["_notify_warns"].append(f"WARN: notify.slack.{key} comes from ${{env:{nsrc[f'unset.slack.{key}']}}}, "
                                             f"which is not set: {unset_tail(merged, project)}")
            if nsrc.get(f"slack.{key}", "").startswith("envref:"):
                info["_slack_env"][key] = nsrc[f"slack.{key}"][7:]
    for var in SLACK_ENV_UNREAD:  # Slack is set per repo: a variable that used to set it for every repo only warns now
        if os.environ.get(var) and f"envref:{var}" not in read:
            info["_notify_warns"].append(f"WARN: {var} is not read: Slack is set per repo; name a destination of {upath} "
                                         f"in the repo and put ${{env:{var}}} in that destination")
    for var, (ch, key) in NOTIFY_ENV.items():  # env wins over every file; an empty variable is no override
        if os.environ.get(var):
            merged.setdefault("notify", {}).setdefault(ch, {})[key] = os.environ[var]
            if (ch, key) in NOTIFY_SECRETS:  # sources names secrets only: the channel is no secret
                nsrc[f"{ch}.{key}"] = f"env:{var}"
    info["_notify_sources"] = {k: v for k, v in nsrc.items() if tuple(k.split(".")) in NOTIFY_SECRETS
                               and (merged.get("notify", {}).get(k.split(".")[0], {}) or {}).get(k.split(".")[1]) is not None}
    if ws and not repo:
        info["repos"] = [{"name": n, "path": str((ws_root / ws["repos"][n]["path"]).resolve()),
                          "depends_on": ws["repos"][n].get("depends_on", []) or []}
                         for n in repo_order(ws)]
    if errors:
        raise ConfigError("\n".join(errors))
    info["_layers"] = labeled  # internal: never printed by resolve
    return merged, info


# ---------- project docs ----------

def doc_rel(val):
    """A repo-relative folder in posix form, without ./ or a trailing slash; the repo root is '.'."""
    return posixpath.normpath(val.replace("\\", "/")) if val.strip() else "."


def not_inside(val):
    """True for an absolute path or one that climbs out of the root it is relative to."""
    return val.startswith(("/", "\\")) or bool(re.match(r"[A-Za-z]:", val)) or ".." in re.split(r"[\\/]", val)


def adr_folders(docs):
    """Every ADR folder: the default first, then each area's, longest prefix first."""
    return [docs.get("adr")] + [a["adr"] for a in docs.get("adr_areas") or []]


def adr_home_clash(docs):
    """An ADR folder that is the home, or holds it, makes the home's index.md and the ADR index one file."""
    home = docs.get("home") or DEFAULT_HOME
    return [f"docs.adr: '{f}' {'is' if f == home else 'holds'} the docs home '{home}'; give the ADRs a folder of their "
            f"own ({home}/adr, or any folder outside the home)." for f in adr_folders(docs)
            if f and (f == home or home.startswith(f + "/"))]


def doc_order(path):
    """os.walk order: a folder's files before its subfolders, each by name."""
    parts = Path(path).parts
    return tuple((1, p) for p in parts[:-1]) + ((0, parts[-1]),)


def _glob_rx(pattern):
    """A glob as a regex over a whole posix path: * and ? stay within a folder, **/ spans folders."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        elif pattern[i] == "[" and "]" in pattern[i + 1:]:
            j = pattern.index("]", i + 1)
            out, i = out + "[" + pattern[i + 1:j].replace("!", "^", 1) + "]", j + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


class DocTree:
    """The files docs: reads. Without ref, the disk. With ref, the repo's files come from that commit (git ls-tree),
    so a task reads the docs its worktrees hold, never uncommitted ones; files outside the repo stay on disk."""

    def __init__(self, repo=None, ref=None):
        self.repo = Path(repo) if repo else None
        self.files = None
        if repo and ref:
            r = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "-z", "--name-only", ref], capture_output=True)
            if r.returncode != 0:
                raise ConfigError(f"docs --ref {ref}: cannot list its files: {r.stderr.decode('utf-8', 'replace').strip()}")
            self.files = [self.repo / f for f in sorted(r.stdout.decode("utf-8", "replace").split("\0")[:-1], key=doc_order)]

    def _split(self, base):
        """(walk the disk too, take committed files): which side answers for base."""
        if self.files is None:
            return True, False
        if base.is_relative_to(self.repo):
            return False, True
        return True, self.repo.is_relative_to(base)

    def _disk(self, files):
        return [f for f in files if self.files is None or not f.is_relative_to(self.repo)]

    def walk(self, base):
        disk, com = self._split(base)
        found = self._disk(_walk_docs(base)) if disk else []
        found += [f for f in self.files if f.is_relative_to(base) and f.suffix.lower() in DOC_SUFFIXES
                  and not set(f.relative_to(base).parts[:-1]) & DOC_SKIP_DIRS] if com else []
        return sorted(found, key=lambda f: doc_order(f.relative_to(base)))

    def glob(self, root, pattern):
        disk, com = self._split(root)
        found = self._disk(f for f in sorted(root.glob(pattern)) if f.is_file()) if disk else []
        rx = _glob_rx(pattern)
        return found + ([f for f in self.files if f.is_relative_to(root) and rx.match(f.relative_to(root).as_posix())]
                        if com else [])

    def is_file(self, p):
        return p in self.files if self.files is not None and p.is_relative_to(self.repo) else p.is_file()

    def is_dir(self, p):
        if self.files is not None and p.is_relative_to(self.repo):
            return any(f.is_relative_to(p) and f != p for f in self.files)
        return p.is_dir()


def index_text(repo, home, ref=None):
    """<home>/index.md from the disk or from commit ref; None when there is none. A LOCAL home is always read from
    the disk, where home_place puts it: git holds no copy of it."""
    place, local = home_place(repo, home)
    if ref and not local:
        r = subprocess.run(["git", "-C", str(repo), "show", f"{ref}:{home}/index.md"], capture_output=True)
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None
    index = place / "index.md"
    try:
        return index.read_text(encoding="utf-8", errors="replace") if index.is_file() else None
    except OSError:
        return None


def home_active(repo, home, ref=None):
    """True when <home>/index.md holds the /tempo:docs stamp line and no building line: only a finished
    /tempo:docs build makes a home active. With ref, the index.md of that commit (a LOCAL home: the disk's)."""
    lines = (index_text(repo, home, ref) or "").splitlines()
    return not any(BUILDING_MARK.search(l) for l in lines) and any(HOME_MARK.search(l) for l in lines)


def index_is_tempo(index):
    """True when an index.md holds the /tempo:docs stamp line or the building line."""
    try:
        text = index.read_text(encoding="utf-8", errors="replace") if index.is_file() else ""
    except OSError:
        return False
    return bool(HOME_MARK.search(text) or BUILDING_MARK.search(text))


def legacy_home(repo, ref=None):
    """True when <repo>/docs is a TEMPO docs home from before 0.46.0 (its index.md holds the stamp or the building
    line): with no docs.home set, it stays the home. With ref, the index.md of that commit."""
    if not ref:
        return index_is_tempo(Path(repo) / LEGACY_HOME / "index.md")
    r = subprocess.run(["git", "-C", str(repo), "show", f"{ref}:{LEGACY_HOME}/index.md"], capture_output=True)
    text = r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""
    return bool(HOME_MARK.search(text) or BUILDING_MARK.search(text))


def default_home(docs, home, legacy):
    """Put the default home (and the ADR folder that follows it) in a merged docs block no block set home in."""
    if "home" in docs.get("explicit", []):
        return
    docs["home"], docs["legacy_home"] = home, legacy
    if "adr" not in docs["explicit"] or (docs.get("adr_map") and "*" not in docs["adr_map"]):
        docs["adr"] = f"{home}/adr"


def find_package(start, repo):
    """The package of a monorepo the run is in: the nearest folder from start up to (not including) the toplevel
    that holds its own .tempo/config.yaml or .tempo/docs; None when there is none."""
    start, repo = Path(start).resolve(), Path(repo).resolve()
    if not start.is_relative_to(repo):
        return None
    for d in [start, *start.parents]:
        if d == repo:
            return None
        if (d / REPO_FILE).is_file() or (d / DEFAULT_HOME).is_dir():
            return d


def package_docs(block, prefix):
    """A package config's docs block with home and adr (and the adr map's keys) made relative to the toplevel; its
    paths and excludes stay relative to the package (the block's root)."""
    out = dict(block)
    join = lambda v: posixpath.normpath(f"{prefix}/{v}") if isinstance(v, str) and v.strip() else v
    if isinstance(out.get("home"), str):
        out["home"] = join(out["home"])
    adr = out.get("adr")
    if isinstance(adr, str):
        out["adr"] = join(adr)
    elif isinstance(adr, dict):
        out["adr"] = {(k if k == "*" else join(k)): join(v) for k, v in adr.items()}
    return out


def main_checkout(repo):
    """The main checkout of a linked worktree, else None."""
    try:
        common = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    main = Path(common).parent.resolve()
    return main if Path(common).name == ".git" and main != Path(repo).resolve() else None


def is_local_folder(repo, rel):
    """True for a repo-relative docs folder git does not track: under .tempo/, or gitignored, and holding no tracked
    file (a committed .tempo/docs is a TRACKED home)."""
    try:
        if ".tempo" not in Path(rel).parts and subprocess.run(
                ["git", "-C", str(repo), "check-ignore", "-q", "--", rel], capture_output=True).returncode != 0:
            return False
        r = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--", rel], capture_output=True)
        return not (r.returncode == 0 and r.stdout.strip(b"\0"))
    except FileNotFoundError:
        return False


def home_place(repo, rel):
    """(absolute folder, local) of a repo-relative docs folder. A LOCAL one in a linked worktree that does not hold
    it is the main checkout's: a worktree holds no untracked file."""
    place, local = Path(repo) / rel, is_local_folder(repo, rel)
    if local and not place.is_dir():
        main = main_checkout(repo)
        if main and (main / rel).is_dir():
            place = main / rel
    return place, local


def merge_docs(layers):
    """Combine docs blocks. Paths add up; index, rules, home, adr and update come from the last block that sets them.
    home and adr stay repo-relative; home defaults to .tempo/docs (default_home may put the legacy docs there), adr
    to <home>/adr. adr may be a map of code path prefix to folder, "*" the default: adr is then that default and
    adr_areas the rest, longest prefix first. explicit names the ones a block set."""
    out = {"sources": [], "index": list(DEFAULT_INDEX), "rules": True, "home": DEFAULT_HOME, "adr": None, "adr_map": None,
           "update": True, "explicit": []}
    for root, block in layers:
        if not isinstance(block, dict):
            continue  # a wrong type: check names it
        out["sources"].append({"root": str(root), "paths": list(block.get("paths") or []),
                               "exclude": list(block.get("exclude") or [])})
        if block.get("index"):
            out["index"] = list(block["index"])
        for key in ("rules", "update"):
            if key in block:
                out[key] = bool(block[key])
        for key in ("home", "adr"):
            val = block.get(key)
            if key == "adr" and isinstance(val, dict) and val:
                out["adr"], out["adr_map"] = None, {k if k == "*" else doc_rel(k): doc_rel(v)
                                                    for k, v in val.items() if isinstance(v, str)}
            elif val and isinstance(val, str):  # a wrong type: check names it
                out[key] = doc_rel(val)
                if key == "adr":
                    out["adr_map"] = None
            else:
                continue
            out["explicit"] = sorted(set(out["explicit"]) | {key})
    amap = out["adr_map"] or {}
    out["adr"] = amap.get("*") or out["adr"] or f"{out['home']}/adr"
    out["adr_areas"] = [{"area": k, "adr": v} for k, v in sorted(amap.items(), key=lambda kv: (-len(kv[0]), kv[0]))
                        if k != "*"]
    return out


def _walk_docs(base):
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in DOC_SKIP_DIRS)
        for f in sorted(filenames):
            if Path(f).suffix.lower() in DOC_SUFFIXES:
                yield Path(dirpath) / f


def expand_docs(docs, repo=None, ref=None):
    """Return doc files as absolute paths, index files first, without duplicates. A block's excludes match its own
    paths' files on the root-relative path or its tail. With repo, every doc file under docs.home and the ADR folders
    is in, whatever docs.paths says, when the home is active or a block set them; the excludes of every block whose
    root holds the repo still apply there, matched on the path from that root (the whole path for a block whose root
    is not the repo). With ref, the repo's files and its home's stamp come from that commit."""
    tree = DocTree(repo, ref)
    repo = Path(repo) if repo else None
    found = []
    for src in docs.get("sources", []):
        root = Path(src["root"])
        hits = []
        for pat in src["paths"]:
            if pat.startswith("re:"):
                hits += [f for f in tree.walk(root) if re.search(pat[3:], f.relative_to(root).as_posix())]
            elif any(ch in pat for ch in "*?["):
                hits += tree.glob(root, pat)
            else:
                target = (root / pat)
                if tree.is_dir(target):
                    hits += tree.walk(target)
                elif tree.is_file(target):
                    hits.append(target)
        for f in hits:
            rel = f.relative_to(root).as_posix() if f.is_relative_to(root) else str(f)
            if any(_matches(rel, x) for x in src["exclude"]):
                continue
            found.append(f.resolve())
    if repo:
        home, explicit = docs.get("home") or DEFAULT_HOME, docs.get("explicit") or []
        with_home = home_active(repo, home, ref) or "home" in explicit
        exclude = [(Path(src["root"]), x, Path(src["root"]) != repo) for src in docs.get("sources", [])
                   if repo.is_relative_to(Path(src["root"])) for x in src["exclude"]]
        adrs = tuple(adr_folders(docs)) if with_home or "adr" in explicit else ()
        for rel in ((home,) if with_home else ()) + adrs:
            if not rel:
                continue
            place, local = home_place(repo, rel)
            if local:  # git keeps no copy: the disk's, whatever ref says
                found += [f.resolve() for f in (_walk_docs(place) if place.is_dir() else ())
                          if not any(_matches((repo / rel / f.relative_to(place)).relative_to(root).as_posix(), x, a)
                                     for root, x, a in exclude)]
            elif tree.is_dir(repo / rel):
                found += [f.resolve() for f in tree.walk(repo / rel)
                          if not any(_matches(f.relative_to(root).as_posix(), x, a) for root, x, a in exclude)]
    seen, unique = set(), []
    for f in found:
        if f not in seen:
            seen.add(f); unique.append(f)
    index = [n.lower() for n in docs.get("index", DEFAULT_INDEX)]
    first = [f for f in unique if f.name.lower() in index]
    return first + [f for f in unique if f.name.lower() not in index]


# ---------- rendering ----------

# Local task ids (T-001 ...) are numbered per checkout: another machine running TEMPO on the same
# project has its own T-001. They name .tempo/ folders only, never a branch, commit, PR or tracker text.
LOCAL_ID = re.compile(r"\bT-\d+\b")

# Branches under tempo/ are TEMPO's own local work branches (work orders, repro). They never leave the
# machine: the task branch, the one that is pushed and opens the PR, follows the repo's convention.
LOCAL_PREFIX = "tempo/"

# Conventional Commits types, and the prefix words repos use for them on branches.
BRANCH_TYPES = ["feat", "fix", "chore", "docs", "refactor", "test", "perf", "build", "ci", "style", "revert"]
TYPE_OF_PREFIX = {"feat": "feat", "feature": "feat", "features": "feat", "story": "feat",
                  "fix": "fix", "bugfix": "fix", "bug": "fix", "chore": "chore", "docs": "docs", "doc": "docs",
                  "refactor": "refactor", "test": "test", "tests": "test", "perf": "perf", "build": "build",
                  "ci": "ci", "style": "style", "revert": "revert"}


def local_name(name):
    """A task branch from before 0.14.0 is itself under tempo/: keep one prefix, not tempo/tempo/."""
    while name.startswith(LOCAL_PREFIX * 2):
        name = name[len(LOCAL_PREFIX):]
    return name


def remote_branch_types(repo, limit=200):
    """The prefix word the repo's remote branches use for each type, e.g. {'feat': 'story', 'fix': 'bugfix'}.

    Reads the most recent remote branches; a word wins when it is the type's most used one. tempo/ and any
    prefix that is not a known type word are ignored. Returns {} when no remote branch carries a type word."""
    try:
        refs = subprocess.run(["git", "-C", str(repo), "for-each-ref", "--sort=-committerdate", "--format=%(refname)",
                               "refs/remotes"], capture_output=True, text=True, check=True).stdout.split()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return {}
    counts = {}
    for r in refs[:limit]:
        name = r.split("/", 3)[-1] if r.count("/") >= 3 else ""
        word = name.split("/", 1)[0] if "/" in name else ""
        if word in TYPE_OF_PREFIX:
            counts[word] = counts.get(word, 0) + 1
    best = {}
    for word, n in counts.items():
        t = TYPE_OF_PREFIX[word]
        if n > counts.get(best.get(t), 0):
            best[t] = word
    return best


def slugify(text, limit=40):
    words = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()
    out = ""
    for w in words:
        if len(out) + len(w) + (1 if out else 0) > limit:
            break
        out = f"{out}-{w}" if out else w
    return out or None


def branch_taken(repo, name):
    """True when a local branch or any remote-tracking branch already has this name."""
    try:
        refs = subprocess.run(["git", "-C", str(repo), "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes"],
                              capture_output=True, text=True, check=True).stdout.split()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False
    return any(r == f"refs/heads/{name}" or (r.startswith("refs/remotes/") and r.split("/", 3)[-1] == name) for r in refs)


def tidy(text):
    """Drop what an empty {ticket} leaves in a message: '()', '[]', '(#)', a leading ': ', double spaces."""
    text = re.sub(r"\s*[(\[][\s#:/-]*[)\]]", "", text)
    text = re.sub(r"^[\s:#/-]+", "", text)
    text = re.sub(r"[\s:#/-]+$", "", text)
    return re.sub(r"\s{2,}", " ", text)


def fill(template, values):
    def sub(m):
        k = m.group(1)
        return str(values[k]) if values.get(k) is not None else m.group(0)
    return re.sub(r"\{([a-z_]+)\}", sub, template)


def env_prefix(env):
    if not env:
        return ""
    def dq(v):  # double quotes, so ${VAR} from an env map still expands in the shell
        return '"' + re.sub(r'(["\\`])', r"\\\1", v) + '"'
    return "export " + " ".join(f"{k}={dq(v)}" for k, v in env.items()) + "; "


# ---------- worktree setup ----------

# Git-ignored files a build usually needs and a new worktree lacks.
SETUP_NAMES = {".fvm", ".env", ".env.local", ".env.development", ".env.development.local", ".env.test",
               ".env.test.local", "local.properties", "key.properties", ".npmrc", "google-services.json",
               "GoogleService-Info.plist"}


# Git-ignored dependency folders an install makes: name -> the manifests one sits beside.
DEP_DIRS = {"node_modules": ("package.json",), "Pods": ("Podfile",), ".venv": ("pyproject.toml", "requirements.txt")}
# The install each lockfile asks for, first match wins; the nearest folder holding one (up to the repo root) decides.
LOCK_INSTALLS = {
    "node_modules": (("pnpm-lock.yaml", "pnpm install --frozen-lockfile"), ("package-lock.json", "npm ci"),
                     ("npm-shrinkwrap.json", "npm ci"), ("yarn.lock", "yarn install --frozen-lockfile"),
                     ("bun.lock", "bun install"), ("bun.lockb", "bun install")),
    "Pods": (("Podfile", "pod install"),),
    ".venv": (("uv.lock", "uv sync"), ("poetry.lock", "poetry install"), ("pyproject.toml", "uv sync"),
              ("requirements.txt", "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt")),
}
NODE_TOOLS = {"npm", "pnpm", "yarn", "bun"}
NODE_INSTALL = {"install", "i", "ci"}
NODE_OPT_VALUE = {"--dir", "-C", "--prefix", "--cwd", "--filter", "-F", "--workspace"}
VENV_INSTALL = re.compile(r"\b(uv\s+(sync|venv|pip\s+install)|pip3?\s+install|-m\s+(pip\s+install|venv|virtualenv)"
                          r"|poetry\s+install|virtualenv)\b")
ELSEWHERE = re.compile(r"(^|[\s;&(])(cd|pushd)\s|\s(--prefix|--dir|-C|--cwd|--project-directory)[\s=]")


def js_workspaces(repo):
    """The package globs of the repo's root JS workspace: pnpm-workspace.yaml packages, else package.json workspaces."""
    try:
        data = load_yaml(Path(repo, "pnpm-workspace.yaml")) or {}
        if data.get("packages"):
            return [str(x) for x in data["packages"]]
    except (OSError, ConfigError, AttributeError):
        pass
    try:
        ws = json.loads(Path(repo, "package.json").read_text(encoding="utf-8")).get("workspaces") or []
        return [str(x) for x in (ws.get("packages") or [] if isinstance(ws, dict) else ws)]
    except (OSError, ValueError, AttributeError):
        return []


def node_installs(line):
    """Whether a shell line runs a JS package install: npm/pnpm/yarn/bun whose subcommand (after its options) is
    install, i or ci, or a bare `yarn`. `pnpm exec ...`, `npm run build` and `yarn test` are not installs."""
    for seg in re.split(r"&&|\|\||[;|&()]", line):
        try:
            words = shlex.split(seg)
        except ValueError:
            words = seg.split()
        while words and (re.match(r"^\w+=", words[0]) or words[0] in ("corepack", "env", "sudo")):
            words = words[1:]  # `CI=1 pnpm install`, `corepack pnpm install`: the tool is the command word
        if not words or words[0] not in NODE_TOOLS:
            continue
        if {"-g", "--global", "--location=global", "global"} & set(words[1:]):
            continue  # a global install (`npm install -g pnpm`, `yarn global add`) makes no node_modules here
        rest, verb = iter(words[1:]), None
        for x in rest:
            if x in NODE_OPT_VALUE:
                next(rest, None)
            elif not x.startswith("-"):
                verb = x
                break
        if verb in NODE_INSTALL or (words[0] == "yarn" and verb is None):
            return True
    return False


def dep_installs(name, line):
    """Whether a worktree.setup line installs a dependency folder named `name`."""
    if name == "node_modules":
        return node_installs(line)
    if name == "Pods":
        return re.search(r"\bpod\s+install\b", line) is not None
    return VENV_INSTALL.search(line) is not None


def js_member(repo, parent):
    """Whether the folder `parent` is a member of the repo's root JS workspace."""
    globs = js_workspaces(repo)
    return bool(parent) and any(fnmatch_path(parent, re.sub(r"^\./", "", g.strip()).rstrip("/").removesuffix("/**"))
                                for g in globs if not g.startswith("!"))


def install_hint(repo, rel):
    """The install line for the dependency folder `rel`, from the lockfile or manifest beside it, as
    `cd <parent> && <install>` for a subfolder; for a member of the root JS workspace, the root's install (a root
    install brings the members). None when nothing says which manager it uses: a parent's lockfile never speaks for a
    folder outside its workspace (`npm ci` there fails without a lockfile beside package.json)."""
    name, parent = rel.split("/")[-1], rel.rpartition("/")[0]
    if name == "node_modules" and js_member(repo, parent):
        parent = ""
    here = Path(parent) if parent else Path()
    cmd = next((c for f, c in LOCK_INSTALLS[name] if Path(repo, here, f).is_file()), None)
    if not cmd and name == "node_modules":  # no lockfile: package.json may still name its manager
        try:
            pm = str(json.loads(Path(repo, here, "package.json").read_text(encoding="utf-8")).get("packageManager") or "")
        except (OSError, ValueError, AttributeError):
            pm = ""
        tool = pm.split("@")[0]
        cmd = f"{tool} install" if tool in NODE_TOOLS else None
    return (f"cd {parent} && {cmd}" if parent else cmd) if cmd else None


def setup_installs(repo, cfg, rel):
    """Whether a worktree.setup line installs the dependency folder `rel`: an install line that names its parent folder,
    or, for the top folder and the members of the root JS workspace, an install line that runs at the worktree root."""
    name, parent = rel.split("/")[-1], rel.rpartition("/")[0]
    lines = [x for x in ((cfg.get("worktree") or {}).get("setup") or []) if dep_installs(name, x)]
    if parent and any(re.search(r"(^|[\s/'\"=])" + re.escape(parent) + r"(/|$|[\s'\";&)])", x) for x in lines):
        return True
    at_root = any(not ELSEWHERE.search(x) for x in lines)
    if not parent or not at_root:
        return at_root and not parent
    return name == "node_modules" and js_member(repo, parent)


def worktree_gaps(repo, cfg):
    """Warn about ignored setup files in the checkout that worktree.copy/link do not bring into a worktree, and about
    ignored dependency folders (node_modules, Pods, .venv beside their manifest) that neither those nor a
    worktree.setup install line bring."""
    if not repo:
        return []
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "--others", "--ignored", "--exclude-standard", "--directory"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return []
    w = cfg.get("worktree") or {}
    covered = [c.strip().strip("/") for c in (w.get("copy") or []) + (w.get("link") or [])]
    gaps, deps = [], []
    for rel in out.stdout.splitlines():
        rel = rel.rstrip("/")
        parts = rel.split("/")
        if parts[0] == ".tempo" or any(rel == c or rel.startswith(c + "/") for c in covered):
            continue
        if parts[-1] in DEP_DIRS and not any(x in DEP_DIRS for x in parts[:-1]):
            if parts[-1] == "Pods" and parts[-2:-1] in (["ios"], ["macos"]) and Path(repo, *parts[:-2], "pubspec.yaml").is_file():
                continue  # a Flutter app's Pods: Flutter runs pod install when it builds for iOS or macOS
            if any(Path(repo, *parts[:-1], m).is_file() for m in DEP_DIRS[parts[-1]]) and not setup_installs(repo, cfg, rel):
                deps.append(rel)
            continue
        if parts[-1] in SETUP_NAMES and "node_modules" not in parts:
            gaps.append(rel)
    def install(rel):
        hint = install_hint(repo, rel)
        return f"(`{hint}`)" if hint else "(no lockfile beside it says which package manager it uses)"
    return ([f"{g} is git-ignored, so a new worktree will not have it; add it to worktree.link (or worktree.copy)"
             for g in sorted(gaps)] +
            [f"{d} is a git-ignored dependency folder and no worktree.setup line installs it, so a new worktree will not "
             f"have it; add a worktree.setup line that installs it {install(d)}, or add it to worktree.link"
             for d in sorted(deps)])


def exclude_line(rel):
    """An info/exclude pattern for exactly this repo path: anchored, no trailing slash, so it also matches a symlink."""
    rel = rel.strip().strip("/")
    return "/" + re.sub(r"([*?\[\\!# ])", r"\\\1", rel)


def ensure_exclude(repo, line=".tempo/"):
    """Keep `line` in the repo's shared info/exclude at most once. Returns (added, path). The common dir is used, so a
    linked worktree writes the main repo's file. /.tempo/, .tempo and /.tempo count as the line; CRLF is read as LF;
    a newline goes before the append only when the file is non-empty and lacks a final one."""
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        raise ValueError((out.stderr.strip() or "not a git repository") + f": {repo}")
    path = Path(out.stdout.strip()) / "info" / "exclude"
    bare = line.strip("/")
    forms = {line, "/" + line, bare, "/" + bare}
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if any(l.rstrip("\r").strip() in forms for l in text.split("\n")):
        return False, path
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="") as fh:
        fh.write(("\n" if text and not text.endswith("\n") else "") + line + "\n")
    return True, path


def keep_out(cfg):
    """worktree.link and worktree.copy paths: they sit in every worktree and never belong in a commit."""
    w = cfg.get("worktree") or {}
    return [p.strip().strip("/") for p in (w.get("link") or []) + (w.get("copy") or []) if p.strip().strip("/")]


# The shell function `setup` emits for each worktree.link entry. It links SRC at DST and then checks that DST resolves to
# SRC: `ln -s` under Git Bash copies or leaves a broken or self-pointing link unless symlinks are allowed (Developer
# Mode, MSYS=winsymlinks:nativestrict), and nothing noticed (#97). On Windows (uname MINGW*, MSYS*, CYGWIN*) it falls
# back to a directory junction, then to a copy with a warning; anywhere, a result that does not resolve exits 1.
# A link that already resolves to SRC stays; any other link at DST (broken, self-pointing, stale) is removed first.
# A fallback copy is listed in the worktree's own git dir (tempo-copies, outside the tree, so nothing to stage); a rerun
# deletes a listed copy and tries the link again, so the copy never goes stale and becomes a link once Windows allows
# it. Any other real folder or file at DST is left alone with a warning: `ln -sfn` onto a folder puts the link inside.
# `cmd //c mklink //J`: MSYS turns a lone `/J` into a path (C:/Program Files/Git/J); `//J` reaches cmd as `/J`, the
# same escape as `//c`. mklink's output is kept for the copy WARN, so the reason a junction failed is visible.
LINK_FN = r"""tempo_link() {
  s=$1 d=$2 win= m= jerr=
  case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) win=1 ;; esac
  if [ ! -e "$s" ]; then echo "WARN: worktree.link: $s does not exist, so $d is not linked" >&2; return 0; fi
  [ "$d" -ef "$s" ] && return 0
  m=$(git -C "$(dirname "$d")" rev-parse --absolute-git-dir 2>/dev/null) && m="$m/tempo-copies"
  if [ -L "$d" ]; then
    rm -f "$d" 2>/dev/null
    if [ -L "$d" ] && [ -n "$win" ]; then cmd //c rmdir "$(cygpath -w "$d")" >/dev/null 2>&1; fi
    if [ -L "$d" ]; then echo "ERROR: worktree.link: cannot remove the old link $d" >&2; return 1; fi
  fi
  if [ -e "$d" ] && [ -n "$m" ] && grep -qxF -- "$d" "$m" 2>/dev/null; then
    rm -rf "$d"
    grep -vxF -- "$d" "$m" > "$m.tmp"; mv -f "$m.tmp" "$m"
  fi
  if [ -e "$d" ]; then
    echo "WARN: worktree.link: $d exists and is not a link or a copy setup made; left as it is" >&2; return 0
  fi
  if [ -n "$win" ]; then MSYS=winsymlinks:nativestrict CYGWIN=winsymlinks:nativestrict ln -sn "$s" "$d" 2>/dev/null
  else ln -sn "$s" "$d"; fi
  [ "$d" -ef "$s" ] && return 0
  if [ -z "$win" ]; then echo "ERROR: worktree.link: $d does not resolve to $s after ln -s" >&2; return 1; fi
  if [ -L "$d" ]; then rm -f "$d"; fi
  if [ -d "$s" ] && [ ! -e "$d" ]; then
    jerr=$(cmd //c mklink //J "$(cygpath -w "$d")" "$(cygpath -w "$s")" 2>&1 | tr -d '\r')
    if [ "$d" -ef "$s" ]; then echo "NOTE: worktree.link: $d is a directory junction to $s (no symlink permission)" >&2; return 0; fi
    if [ -L "$d" ]; then cmd //c rmdir "$(cygpath -w "$d")" >/dev/null 2>&1; rm -f "$d" 2>/dev/null; fi
  fi
  if [ ! -e "$d" ] && [ ! -L "$d" ] && cp -R "$s" "$d" && [ -e "$d" ]; then
    if [ -n "$m" ]; then printf '%s\n' "$d" >> "$m"; fi
    echo "WARN: worktree.link: copied $s to $d, not linked (no symlink or junction${jerr:+: mklink said $jerr}); setup refreshes the copy on a rerun; turn on Windows Developer Mode for symlinks" >&2
    return 0
  fi
  echo "ERROR: worktree.link: $d does not resolve to $s (symlink, junction and copy all failed${jerr:+; mklink said $jerr})" >&2; return 1
}"""
# On one line, so each link step stands alone: an agent may run the printed lines one at a time.
LINK_FN = "".join(l.strip() + (" " if l.rstrip().endswith(("{", "then", "else")) else "; ")
                  for l in LINK_FN.splitlines()).rstrip("; ")


def _sh(path):
    """A path quoted for the bash lines setup and teardown print. Forward slashes: on native Windows the paths are
    WindowsPaths, and Git Bash reads C:/x as a path in every tool, while C:\\x is up to each tool."""
    return shlex.quote(path.as_posix())


def sparse_checkout(repo):
    """True when the checkout uses sparse-checkout: a worktree added from it starts sparse too."""
    r = subprocess.run(["git", "-C", str(repo), "config", "--bool", "--get", "core.sparseCheckout"],
                       capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == "true"


def setup_steps(cfg, repo, wt):
    """The shell lines that make worktree wt of repo usable: exclude, the full tree (sparse-checkout off, submodules),
    copy, link, then the setup commands."""
    w = cfg.get("worktree") or {}
    steps = []
    full_tree = []
    if sparse_checkout(repo):
        # A builder or QA in a sparse worktree misses files outside the cone: a test, a caller, a fixture.
        full_tree.append(f"git -C {_sh(wt)} sparse-checkout disable")
    if Path(repo, ".gitmodules").is_file():
        # git worktree add leaves submodule folders empty; the build and the tests need them filled.
        full_tree.append(f"git -C {_sh(wt)} submodule update --init --recursive")
    if keep_out(cfg):
        # The links and copies sit in the worktree as untracked paths. Exclude them for every worktree of the
        # repo (info/exclude is shared), so `git add -A` never stages them, whatever .gitignore says.
        pats = " ".join(shlex.quote(exclude_line(p)) for p in keep_out(cfg))
        steps.append(f"x=\"$(git -C {_sh(wt)} rev-parse --path-format=absolute --git-common-dir)/info/exclude\" && "
                     f"mkdir -p \"$(dirname \"$x\")\" && for p in {pats}; do grep -qxF -- \"$p\" \"$x\" 2>/dev/null || "
                     f"printf '%s\\n' \"$p\" >> \"$x\"; done")
    steps += full_tree
    for f in w.get("copy", []):
        # A rerun refreshes the copy: a folder's contents go into the folder (`cp -R src dst` onto an existing
        # folder nests src inside it), a file is overwritten, and a link left there (say from worktree.link) goes
        # first, so the copy never writes through it into the main checkout.
        s, d = _sh(repo / f), _sh(wt / f)
        steps.append(f"if [ -L {d} ]; then rm -f {d}; fi; "
                     f"if [ -d {s} ]; then mkdir -p {d} && cp -R {s}/. {d}; "
                     f"elif [ -e {s} ]; then mkdir -p {_sh((wt / f).parent)} && cp {s} {d}; "
                     f"else echo 'WARN: missing {f}' >&2; fi")
    for f in w.get("link", []):
        steps.append(f"{LINK_FN}; mkdir -p {_sh((wt / f).parent)} && tempo_link {_sh(repo / f)} {_sh(wt / f)} || exit 1")
    env = {**(cfg.get("env") or {}), **(w.get("env") or {})}
    name = re.sub(r"[^a-z0-9]+", "_", wt.name.lower()).strip("_")
    for cmd in w.get("setup", []):
        steps.append(f"(cd {_sh(wt)} && {env_prefix(env)}{fill(cmd, {'worktree': name})})")
    return steps


def teardown_steps(cfg, wt):
    """The shell lines worktree.teardown runs in worktree wt."""
    w = cfg.get("worktree") or {}
    env = {**(cfg.get("env") or {}), **(w.get("env") or {})}
    name = re.sub(r"[^a-z0-9]+", "_", wt.name.lower()).strip("_")
    return [f"(cd {_sh(wt)} && {env_prefix(env)}{fill(c, {'worktree': name})})" for c in w.get("teardown", [])]


def link_gaps(repo, cfg):
    """Warn about worktree.link paths that .gitignore does not ignore as a symlink (`node_modules/` matches a folder only)."""
    links = [p.strip().strip("/") for p in ((cfg.get("worktree") or {}).get("link") or []) if p.strip().strip("/")]
    if not repo or not links:
        return []
    gd = subprocess.run(["git", "-C", str(repo), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True)
    if gd.returncode != 0:
        return []
    out = []
    for rel in links:
        if not Path(repo, rel).exists():
            out.append(f"worktree.link {rel}: {Path(repo, rel)} does not exist, so setup has nothing to link there")
        # Ask git about the path in an empty tree that holds only the .gitignore files on its way: a missing path is
        # matched as a file, the way a link is, while the real folder in the checkout would match `node_modules/`.
        with tempfile.TemporaryDirectory() as tmp:
            parts = rel.split("/")
            for i in range(len(parts)):
                src = Path(repo, *parts[:i], ".gitignore")
                if src.is_file():
                    dst = Path(tmp, *parts[:i], ".gitignore")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dst)
            r = subprocess.run(["git", "--git-dir", gd.stdout.strip(), "--work-tree", tmp, "check-ignore", "-q",
                                "--no-index", "--", rel], cwd=tmp, capture_output=True, text=True)
        if r.returncode == 0:
            continue
        if r.returncode != 1:
            continue  # git could not answer; say nothing
        v = subprocess.run(["git", "-C", str(repo), "check-ignore", "-v", "--no-index", "--", rel + "/"],
                           capture_output=True, text=True)
        name = parts[-1]
        if v.returncode == 0 and v.stdout.strip():
            src, _, pattern = v.stdout.split("\t")[0].split(":", 2)
            out.append(f"worktree.link {rel}: {src} ignores it only as a folder (`{pattern}`), so the symlink a worktree "
                       f"gets is not ignored and `git add -A` there stages it; write `{name}` without the slash")
        else:
            out.append(f"worktree.link {rel} is not git-ignored, so `git add -A` in a worktree stages the symlink; "
                       f"add `{name}` (no trailing slash) to .gitignore")
    return out


# ---------- platform targets ----------

def ci_gaps(cfg):
    """Settings that make CI-WAIT wait for nothing, or for the wrong thing."""
    out, rounds = [], (cfg.get("limits") or {}).get("ci_rounds") or 0
    both = sorted(set((cfg.get("pr") or {}).get("required_checks") or []) & set((cfg.get("pr") or {}).get("ignored_checks") or []))
    if both:
        out.append(f"pr.ignored_checks and pr.required_checks both name {', '.join(both)}: a check CI-WAIT ignores is not waited for")
    if (cfg.get("pr") or {}).get("reviewers") and not rounds:
        out.append("pr.reviewers is set but limits.ci_rounds is 0: nothing waits for them or reads what they say on the PR")
    if "evidence_branch" in (cfg.get("pr") or {}):
        out.append("pr.evidence_branch is ignored since 0.39.1: QA screenshots are attached to the PR comment, never "
                   "committed; remove the key")
    return out


# an option or variable that limits how many CPUs a test or build command uses
CPU_CAP = re.compile(r"(?:^|\s)(?:-j|-n|-c|-w|-T|--(?:jobs|test-threads|maxWorkers|max-workers|workers|numprocesses|concurrency|parallel))[= ]?\d+%?(?=\s|$)|"
                     r"(?:^|\s)(?:--runInBand|-i)(?=\s|$)|\b(?:CARGO_BUILD_JOBS|RUST_TEST_THREADS|GOMAXPROCS|CMAKE_BUILD_PARALLEL_LEVEL|VITEST_MAX_\w+|forkCount)=")
CPU_ENV = {"CARGO_BUILD_JOBS", "RUST_TEST_THREADS", "GOMAXPROCS", "CMAKE_BUILD_PARALLEL_LEVEL"}
PARALLEL_BUILD = re.compile(r"\b(?:cargo|go|ninja|bazel|xcodebuild|gradlew?)\b")  # builds that take every CPU unless told otherwise


def cpu_gaps(cfg):
    """test_one limits its workers and the whole test or build command does not: the longest runs take every CPU."""
    c = cfg.get("commands") or {}
    capped = next((k for k in ("test_local", "test_one") if CPU_CAP.search(c.get(k) or "")), None)
    if not capped or CPU_ENV & set(cfg.get("env") or {}):
        return []
    open_ = [k for k in ("test", "build") if c.get(k) and not CPU_CAP.search(c[k]) and (k == "test" or PARALLEL_BUILD.search(c[k]))]
    return [f"commands.{capped} limits its workers, but no limit shows in {' and '.join('commands.' + k for k in open_)}: a whole run "
            "can use every CPU. Give it the same kind of option, in config.local.yaml when it is for this machine only"] if open_ else []


def setting_notes(cfg):
    """NOTE: lines of `check`: settings TEMPO no longer reads."""
    out = []
    if (cfg.get("gates") or {}).get("full_bars") is not None:
        out.append("NOTE: gates.full_bars is not used any more: a task runs only the tests its change affects, and /tempo:verify "
                   "runs the whole suite. Remove it when it suits you; a target only CI should run takes run: ci")
    if (cfg.get("limits") or {}).get("merge_wait_minutes") is not None:
        out.append("NOTE: limits.merge_wait_minutes is not used any more: a task ends when its PR is green and quiet, and "
                   "never waits for the merge. Remove it when it suits you")
    return out


def tracked_files(repo, ref=None):
    args = ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", ref] if ref else ["git", "-C", str(repo), "ls-files"]
    out = subprocess.run(args, capture_output=True, text=True)
    if out.returncode != 0:
        raise ConfigError(f"cannot list files ({' '.join(args[3:])}): {out.stderr.strip()}")
    return out.stdout.splitlines()


def scoped_runs(tg, changed, files, repo=None, ref=None):
    """Group the tests a target should run by package: the changed test files, and the tests that match a changed file
    by name or, with ref (a commit), directly import it. Returns (runs, files with no test, {file: importing tests} over
    the limit)."""
    globs = tg.get("test_globs") or TEST_GLOBS
    packages, present = packages_in(files, tg.get("package_markers")), set(files)
    tests, sources = {}, {}
    for f in files:
        kind = tests if is_test(f, globs) else sources
        kind.setdefault(package_of(f, packages), {}).setdefault(f.rsplit("/", 1)[-1].split(".", 1)[0], []).append(f)
    code = [f for f in changed if not is_test(f, globs)]
    found = importers(repo, ref, code, files, packages, globs) if repo and ref else {}
    picked, unmapped, many = {}, [], {}
    for rel in changed:
        if is_test(rel, globs):
            hits = [rel] if rel in present else []
        else:
            hits = by_name(rel, tests, sources, packages)
            use = sorted(found.get(rel) or ())
            if len(use) > IMPORT_LIMIT:
                many[rel] = len(use)
            else:
                hits = [*hits, *use]
            if not hits and rel not in many:
                unmapped.append(rel)
        for t in hits:
            picked.setdefault(package_of(t, packages), set()).add(t)
    runs = []
    for pkg in sorted(picked):
        cut = len(pkg) + 1 if pkg else 0
        runs.append((pkg, sorted(t[cut:] for t in picked[pkg])))
    return runs, unmapped, many


# ---------- legacy migration ----------

LEGACY_MAP = {
    "test": ("commands", "test"), "test-one": ("commands", "test_one"), "build": ("commands", "build"),
    "typecheck": ("commands", "typecheck"), "lint": ("commands", "lint"), "run-app": ("commands", "run_app"),
    "base-branch": ("git", "base_branch"), "worktree-root": ("git", "worktree_root"),
    "max-parallel-builders": ("limits", "max_parallel_builders"), "review-rounds": ("limits", "review_rounds"),
    "qa-rounds": ("limits", "qa_rounds"), "repro-hypotheses": ("limits", "repro_hypotheses"),
    "repro-minutes": ("limits", "repro_minutes"), "pr-tool": ("pr", "tool"),
}
ASSIGN = re.compile(r"^([A-Z_][A-Z0-9_]*)=(\S+)\s+")


def migrate_md(text):
    cfg = {"version": 1}
    unmapped = []
    env = {}
    for line in text.splitlines():
        m = re.match(r"^\s*-\s*([A-Za-z0-9_/ -]+?):\s*(.*?)\s*$", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if key in LEGACY_MAP:
            sec, k = LEGACY_MAP[key]
            if val in ("NIL", "", "none"):
                v = None
            elif sec == "limits":
                v = int(re.match(r"\d+", val).group(0))
            else:
                v = val.replace("{{pattern}}", "{pattern}").replace("<module>", "{module}")
            if sec == "commands" and v:
                while ASSIGN.match(v):
                    a = ASSIGN.match(v)
                    env[a.group(1)] = a.group(2)
                    v = v[a.end():]
            cfg.setdefault(sec, {})[k] = v
        elif key == "branch-prefix":
            base = val.split(" (")[0].strip()
            base = re.sub(r"[A-Z][A-Z0-9]+-\d+", "{ticket}", base)
            cfg.setdefault("git", {})["branch"] = base + "{ticket}" if base.endswith("/") else base
            if "{ticket}" in base:
                cfg.setdefault("task", {})["id"] = "ticket"
        elif key == "open-as-draft":
            cfg.setdefault("pr", {})["draft"] = val.lower().startswith("y")
        elif key == "commit-flag":
            cfg.setdefault("git", {}).setdefault("commit", {})["extra_args"] = [val.split()[0]]
        else:
            unmapped.append(f"{key}: {val}")
    if env:
        cfg["env"] = env
    return cfg, unmapped


# ---------- CLI ----------

# ---------- init: every key, its source, and this machine ----------

ANSWERS_FILE = Path(".tempo/init-answers.yaml")
INIT_SOURCES = ("detected", "answered", "guess", "default", "machine")
_UNSET = object()


def schema_keys():
    """Every setting of a repo file as a dotted key, in schema order: the leaves, where a mapping with fixed
    properties stops (lists, maps of free keys and scalars are one key each). `version` is not a setting."""
    defs = schema()["$defs"]

    def node(n):
        while "$ref" in n:
            n = defs[n["$ref"].split("/")[-1]]
        return n

    def walk(n, path):
        n = node(n)
        if "properties" in n:
            for k, v in n["properties"].items():
                if not v.get("x-removed"):  # accepted in an old file, and no setting any more
                    yield from walk(v, path + [k])
        else:
            yield ".".join(path)

    return [k for k in walk(defs["repoFile"], []) if k != "version"]


def get_path(data, key):
    cur = data
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _UNSET
        cur = cur[part]
    return cur


def key_value(cfg, key, info=None):
    """The resolved value of a dotted key. docs.paths and docs.exclude add up over every docs block. A language
    key no file sets is null: it follows the top-level language, so changing that never makes it CHANGED; so is
    docs.adr, which follows docs.home."""
    if info and key in info.get("_followed", ()):
        return None
    if key in ("docs.paths", "docs.exclude"):
        field = key.split(".")[1]
        return [p for src in (cfg.get("docs") or {}).get("sources", []) for p in src[field]]
    if key == "docs.adr" and (cfg.get("docs") or {}).get("adr_map"):
        return cfg["docs"]["adr_map"]
    v = get_path(cfg, key)
    if key in ("notify.%s.%s" % sk for sk in NOTIFY_SECRETS) and v not in (_UNSET, None):
        return "<set>"  # never a secret in `keys` output or in the init record
    return None if v is _UNSET else v


def answers_path(repo):
    """The init record: the repo's own, else the main checkout's when repo is a linked worktree."""
    repo = Path(repo)
    try:
        common = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
        if Path(common).name == ".git" and not (repo / ANSWERS_FILE).is_file():
            return Path(common).parent / ANSWERS_FILE
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    return repo / ANSWERS_FILE


def load_answers(path):
    if not path.is_file():
        return {}
    data = load_yaml(path)
    keys = data.get("keys") or {}
    if not isinstance(keys, dict):
        raise ConfigError(f"{path}: keys: SHALL be a mapping of dotted key to {{source, value, at}}")
    return keys


def key_rows(cfg, info, prefixes=()):
    """One row per schema key: value, the file kind that set it last, the init record and a flag.
    flag: CHANGED when the value differs from the one recorded (the code, a hand edit or another file moved it),
    GUESS when init recorded a guess, UNRECORDED when init never recorded the key, else empty."""
    answers = load_answers(answers_path(info["repo"])) if info.get("repo") else {}
    rows = []
    for key in schema_keys():
        if prefixes and not any(key == p or key.startswith(p.rstrip(".") + ".") for p in prefixes):
            continue
        value = key_value(cfg, key, info)
        file = "default" if key.startswith("docs.") else "unset"  # docs: built in; else derived (pr.base) or absent
        for kind, layer in info.get("_layers", []):
            if get_path(layer, key) is not _UNSET:
                file = kind
        rec = answers.get(key) or {}
        source = rec.get("source", "")
        # before 0.41.0 a language key no file set was recorded as "en": kept at its old default, it now follows
        # language. A detected or answered "en" was a choice of the team's, so it shows CHANGED and init asks again.
        # A followed key whose old record names the value it resolves to now, or was recorded as a default (it
        # followed then too: docs.adr recorded as <old home>/adr), has not changed either.
        old = rec.get("value")
        same = old == value or (key in info.get("_followed", ()) and
                                (old == get_path(cfg, key) or rec.get("source") == "default"))
        if key == "docs.home" and rec.get("source") == "default" and "home" not in (cfg.get("docs") or {}).get("explicit", []):
            same = True  # the built-in default moved (docs -> .tempo/docs in 0.46.0): still the default
        if not rec:
            flag = "UNRECORDED"
        elif not same:
            flag = "CHANGED"
        elif source == "guess":
            flag = "GUESS"
        else:
            flag = ""
        rows.append({"key": key, "value": value, "file": file, "source": source, "flag": flag,
                     "note": rec.get("note", "")})
    return rows


def record_keys(cfg, info, keys, source, note=None, today=None):
    """Write each key's resolved value and its source to the init record. Unchanged entries keep their date,
    so a rerun that changes nothing leaves the file as it was. Return the lines to print."""
    known = set(schema_keys())
    bad = [k for k in keys if k not in known]
    if bad:
        raise ConfigError("record: not a config key: " + ", ".join(bad) + " (`keys` lists them)")
    if not info.get("repo"):
        raise ConfigError("record: not inside a git repository")
    path = answers_path(info["repo"])
    answers = load_answers(path)
    today = today or __import__("datetime").date.today().isoformat()
    out, changed = [], False
    for key in keys:
        value = key_value(cfg, key, info)
        old = answers.get(key) or {}
        new = {"source": source, "value": value}
        if note:
            new["note"] = note
        elif old.get("note") and old.get("source") == source:
            new["note"] = old["note"]
        if old and old.get("source") == source and old.get("value") == value and old.get("note") == new.get("note"):
            out.append(f"UNCHANGED: {key} ({source})")
            continue
        new["at"] = today
        answers[key] = new
        changed = True
        out.append(f"RECORDED: {key} = {json.dumps(value, ensure_ascii=False)} ({source})")
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        ordered = {k: answers[k] for k in [*schema_keys(), *sorted(answers)] if k in answers}
        head = ("# Written by /tempo:init through tempo_config.py record: where each key's value came from, so a rerun\n"
                "# asks only about what is new, a guess, or changed. Machine-local, like the rest of .tempo/.\n")
        path.write_text(head + yaml.safe_dump({"version": 1, "keys": ordered}, sort_keys=False,
                                              allow_unicode=True, width=1000), encoding="utf-8")
    return out


def machine_facts():
    """CPUs, total and free memory in MB, and the 1-minute load, or None for what cannot be read here (Windows has
    no load average)."""
    facts = {"os": sys.platform, "cpus": os.cpu_count() or 1, "memory_mb": None, "free_mb": None, "load1": None}
    try:
        facts["load1"] = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):  # Windows has no load average
        pass
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", encoding="utf-8") as f:
                info = {l.split(":")[0]: int(l.split()[1]) for l in f if l.split()[1:2] and l.split()[1].isdigit()}
            facts["memory_mb"] = info.get("MemTotal", 0) // 1024 or None
            facts["free_mb"] = info.get("MemAvailable", 0) // 1024 or None
        elif sys.platform == "darwin":
            run = lambda *c: subprocess.run(list(c), capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
            facts["memory_mb"] = int(run("sysctl", "-n", "hw.memsize").strip()) // 2 ** 20
            ncpu = run("sysctl", "-n", "hw.ncpu").strip()
            facts["cpus"] = int(ncpu) if ncpu.isdigit() else facts["cpus"]
            out = run("vm_stat")
            page = int(re.search(r"page size of (\d+) bytes", out).group(1))
            pages = dict(re.findall(r"^Pages ([a-z ]+):\s+(\d+)\.", out, re.M))
            facts["free_mb"] = sum(int(pages.get(k, 0)) for k in ("free", "inactive", "speculative")) * page // 2 ** 20
        elif sys.platform == "win32":
            facts["memory_mb"], facts["free_mb"] = win_memory() or (None, None)
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        pass
    return facts


def win_memory():
    """(total MB, free MB) from GlobalMemoryStatusEx, or None. The same read as tempo_os.memory, which this
    standalone script cannot import."""
    import ctypes

    class Status(ctypes.Structure):  # MEMORYSTATUSEX
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("avail", ctypes.c_ulonglong), ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                    ("avail_extended", ctypes.c_ulonglong)]
    st = Status()
    st.length = ctypes.sizeof(Status)
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(st)):
        return None
    return st.total // 2 ** 20, st.avail // 2 ** 20


def machine_suggest(f):
    """Concurrency for this machine, from its facts. A starting point, tuned after a few runs:
    a builder wants about 3 CPUs and 6 GB, a heavy run about 6 CPUs and 8 GB."""
    cpus, mem_gb = f["cpus"], (f["memory_mb"] or 0) / 1024
    fits = max(1, min(cpus // 3, int(mem_gb // 6) if f["memory_mb"] else cpus))  # builders the whole machine holds
    builders = min(4, fits)
    slots = max(1, min(4, cpus // 6, int(mem_gb // 8) if f["memory_mb"] else 4))
    # workspace children multiply the builders: keep children x builders within what the machine holds
    limits = {"max_parallel_builders": builders, "max_parallel_children": max(1, min(4, fits // builders)),
              "heavy_slots": slots}
    if f["memory_mb"] and f["free_mb"] is not None:
        limits["heavy_min_free_mb"] = min(2048, max(512, f["memory_mb"] // 16 // 256 * 256))
    notes = []
    if f["load1"] is not None and f["load1"] / cpus > 0.7:
        notes.append(f"the machine was busy when measured (load {f['load1']} / {cpus} CPUs); the suggestion counts "
                     "CPUs and memory, not the load")
    if f["memory_mb"] is None:
        notes.append("total memory could not be read here; the suggestion counts CPUs only")
    if f["free_mb"] is None:
        notes.append("free memory cannot be read here, so heavy_min_free_mb stays off")
    elif f["load1"] is None:
        notes.append("no load average here (Windows), so heavy_max_load never holds a run; heavy_min_free_mb does")
    return {"limits": limits, "test_workers": max(1, cpus // builders), "notes": notes}


class Parser(argparse.ArgumentParser):
    # Usage errors exit 1; 2 is reserved for a missing dependency (the orchestrator's uv fallback).
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def main(argv=None):
    p = Parser(prog="tempo_config.py", description=__doc__.split("\n")[0])
    p.add_argument("--repo", default=".")
    # --repo is also accepted after the subcommand; SUPPRESS keeps a root value when it is absent there.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS)
    sp = p.add_subparsers(dest="cmd", required=True)
    add = lambda name: sp.add_parser(name, parents=[common])
    c = add("check"); c.add_argument("files", nargs="*")
    r = add("resolve"); r.add_argument("--format", choices=["json", "yaml"], default="json")
    n = add("names")
    n.add_argument("--task", help="the local task id; accepted for logs, never used in a name")
    n.add_argument("--type", default="feat", choices=BRANCH_TYPES,
                   help="Conventional Commits type of the change: feat, fix, chore ... (default feat)")
    n.add_argument("--ticket"); n.add_argument("--slug")
    n.add_argument("--suffix", help="appended to the task branch, e.g. s2 for a split task's second slice")
    n.add_argument("--branch", help="an existing task branch (from state): derive work-order and repro names from it")
    n.add_argument("--wo", type=int, nargs="*", default=[])
    m = add("cmd"); m.add_argument("name"); m.add_argument("--var", action="append", default=[])
    q = add("qa"); q.add_argument("--paths", nargs="*", help="changed files: only the surfaces they touch, and what those need")
    t = add("targets"); t.add_argument("--paths", nargs="*")
    t.add_argument("--ref", help="find test files in this commit (default: the files git tracks in the checkout)")
    t.add_argument("--full", action="store_true", help="every target but run: ci; a whole command prints only with --verify")
    t.add_argument("--critical", action="store_true", help="include the targets that run for critical changes only")
    t.add_argument("--final", action="store_true", help="include run: final targets (the integrate after the last wave)")
    t.add_argument("--fix", action="store_true", help="a fix round: run: final targets print too")
    t.add_argument("--scoped-only", action="store_true", help=argparse.SUPPRESS)  # always so now; an older caller passes it
    t.add_argument("--verify", action="store_true", help="/tempo:verify only: print whole commands")
    bs = add("bars"); bs.add_argument("--paths", nargs="*", default=[])
    for flag in ("--critical", "--final"):  # they once chose the whole suite; an older caller may pass them
        bs.add_argument(flag, action="store_true", help=argparse.SUPPRESS)
    ps = add("pr-size"); ps.add_argument("--base", required=True); ps.add_argument("--head", required=True)
    s = add("setup"); s.add_argument("--worktree", required=True)
    add("exclude")
    td = add("teardown"); td.add_argument("--worktree", required=True)
    add("repos")
    add("state-db")
    add("validation")
    dc = add("docs"); dc.add_argument("--format", choices=["list", "json"], default="list")
    dc.add_argument("--ref", help="read the repo's docs and its home's stamp from this commit (git ls-tree), not the working tree")
    g = add("migrate"); g.add_argument("file")
    tk = add("ticket"); tk.add_argument("key", nargs="?", help="read this ticket's full body (the plugin's atl.py is found by itself; no PATH needed)")
    tk.add_argument("--text", help="find the ticket named first in this text")
    ts = add("ticket-state"); ts.add_argument("task_id", help="the task id: its ticket key, with or without the -<n> a second claim adds")
    cr = add("ci-rules"); cr.add_argument("--out", help="write the JSON here, for tempo_ci.py --rules")
    tn = add("ticket-news"); tn.add_argument("key"); tn.add_argument("--task", required=True)
    tn.add_argument("--start", action="store_true", help="save the ticket as the task found it, once")
    tn.add_argument("--ack", action="store_true", help="what the last call printed is handled")
    tm = add("ticket-comment"); tm.add_argument("key"); tm.add_argument("--task", required=True); tm.add_argument("--body-file", required=True)
    tl = add("tickets")
    tl.add_argument("--jql", help="Jira: the tickets this JQL finds")
    tl.add_argument("--epic", help="Jira: the epic's children (parent = KEY), not the epic itself")
    tl.add_argument("--sprint", help="Jira: the tickets of this sprint id")
    tl.add_argument("--board", help="Jira: the tickets on this board id (agile API)")
    tl.add_argument("--gh-issues", nargs="?", const="", metavar="SEARCH", help="GitHub: the --repo checkout's issues, optionally a search")
    tl.add_argument("--gh-project", metavar="OWNER/N", help="GitHub: the issues on this Projects board")
    tl.add_argument("--project", help="Jira project key for --jql or --sprint (else atl's .atlassian.json)")
    tl.add_argument("--all", action="store_true", help="list done tickets too")
    tl.add_argument("--limit", type=int, default=100)
    tl.add_argument("--account", help="atl account alias")
    tl.add_argument("--json", action="store_true", help="print a JSON array of tickets")
    du = add("dupes"); du.add_argument("--ticket", required=True)
    du.add_argument("--branch", action="append", required=True, help="the task's own branch; repeat for a split task's slices")
    la = add("landed"); la.add_argument("--item", action="append", required=True, metavar="LABEL=TEXT")
    la.add_argument("--skip", action="append", default=[], metavar="BRANCH")
    sy = add("sync"); sy.add_argument("event", choices=["start", "pr", "merged"]); sy.add_argument("--text", required=True)
    sy.add_argument("--task", help="the task folder: record in its state that this event's sync ran (tempo_state.py synced)")
    sy.add_argument("--forward", action="store_true", help="move the card only from a status TEMPO gave it")
    sy.add_argument("--check", action="store_true", help="write nothing: print SYNC: DUE when the event would sync, else SYNC: OFF")
    cl = add("claim"); cl.add_argument("--item", action="append", required=True, metavar="LABEL=TEXT"); cl.add_argument("--record", required=True)
    cl.add_argument("--apart", action="append", default=[], metavar="TEXT", help="a ticket that is an item of its own and not claimed now")
    uc = add("unclaim"); uc.add_argument("--item", action="append", metavar="LABEL"); uc.add_argument("--record", required=True)
    ks = add("keys"); ks.add_argument("prefixes", nargs="*", help="only these keys or sections, e.g. limits pr.draft")
    ks.add_argument("--format", choices=["tsv", "json"], default="tsv")
    rc = add("record"); rc.add_argument("keys", nargs="+")
    rc.add_argument("--source", required=True, choices=INIT_SOURCES)
    rc.add_argument("--note", help="why: the evidence for a detected value, or what a guess rests on")
    ns = add("notify-settings"); ns.add_argument("--reveal", action="store_true", help="print the secrets (the notifier only)")
    add("notify-destinations")
    mh = add("machine"); mh.add_argument("--format", choices=["lines", "json"], default="lines")
    a = p.parse_args(argv)

    try:
        if a.cmd == "check":
            if a.files:
                errs = []
                for f in a.files:
                    if Path(f).resolve() == notify_file().resolve():  # the user notify file: not a repo file
                        data, yerr = load_notify_yaml(f)
                        errs += [yerr] if yerr else validate_notify_file(data, f)
                        if notify_perm_warning(f):
                            print("WARN: " + notify_perm_warning(f))
                        continue
                    data = load_yaml(f)
                    user = Path(f).resolve() == user_config_file().resolve()
                    if user:
                        data.setdefault("version", 1)  # optional in the user config file
                    errs += validate(data, f)
                    if user and "docs" in data:
                        print("WARN: " + user_docs_warning(f))
                    for w in drop_user_slack(data, f) if user else []:
                        print("WARN: " + w)
                    if Path(f).name == LOCAL_FILE.name and "docs" in data:
                        print(f"WARN: {f}: docs: ignored here; the docs are shared, not per machine. "
                              "Move the block to .tempo/config.yaml or delete it.")
                if errs:
                    print("\n".join(errs)); print(f"FAIL: {len(errs)} finding(s)"); return 1
                print(f"PASS: {len(a.files)} file(s)"); return 0
            cfg, info = resolve(a.repo)
            if info["_notify_errors"]:
                print("\n".join(info["_notify_errors"])); print(f"FAIL: {len(info['_notify_errors'])} finding(s)"); return 1
            if " " in (info.get("repo") or ""):
                info["warnings"].append(f"repo path '{info['repo']}' contains a space: melos splits it on Windows; "
                                        "a checkout path without spaces avoids that")
            if info.get("repo") and sparse_checkout(info["repo"]):
                info["warnings"].append("the checkout uses sparse-checkout: `setup` turns it off in every TEMPO worktree, "
                                        "so builders and QA see every file; a large repo's worktree takes longer to add")
            if info.get("_notify_perm"):
                info["warnings"].append(info["_notify_perm"])
            for w in info["warnings"] + worktree_gaps(info.get("repo"), cfg) + link_gaps(info.get("repo"), cfg) + ci_gaps(cfg) + cpu_gaps(cfg):
                print("WARN: " + w)
            moved = state_location_warning(cfg, info.get("repo") or Path(a.repo).resolve())
            if moved:
                print("WARN: " + moved)
            for w in info["_notify_warns"]:  # already carry their WARN: prefix
                print(w)
            print("".join(n + "\n" for n in setting_notes(cfg)) + "PASS: " + ", ".join(info["files"])); return 0

        if a.cmd == "tickets":
            why = tickets_usage(a)
            if why:
                print(f"TICKETS: FAILED {why}"); return 1
            try:
                tickets, more, words = list_tickets(a, str(Path(a.repo).resolve()))
            except TicketsError as e:
                print(f"TICKETS: FAILED {e}"); return 2
            if a.json:
                print(json.dumps(tickets, indent=2, ensure_ascii=False))
                if more:
                    print(f"WARN: more than {a.limit} tickets; raise --limit", file=sys.stderr)
                return 0
            print("\n".join(tickets_lines(tickets, more, words, a.limit))); return 0

        if a.cmd == "exclude":
            try:
                added, path = ensure_exclude(Path(a.repo).resolve())
            except (ValueError, OSError) as e:
                print(f"EXCLUDE: FAILED {e}"); return 1
            print(f"EXCLUDE: {'ADDED' if added else 'PRESENT'} {path}"); return 0

        if a.cmd == "machine":
            f = machine_facts()
            sug = machine_suggest(f)
            if a.format == "json":
                print(json.dumps({"machine": f, **sug}, indent=2)); return 0
            mem = f"{f['memory_mb']} MB memory" if f["memory_mb"] else "memory unknown"
            free = f"{f['free_mb']} MB free" if f["free_mb"] is not None else "free memory unknown"
            load = f"load {f['load1']}" if f["load1"] is not None else "no load average"
            print(f"MACHINE: {f['os']}, {f['cpus']} CPUs, {mem}, {free}, {load}")
            for k, v in sug["limits"].items():
                print(f"SUGGEST: limits.{k}: {v}")
            print(f"TEST_WORKERS: {sug['test_workers']}")
            for n in sug["notes"]:
                print(f"NOTE: {n}")
            return 0

        if a.cmd == "migrate":
            cfg, unmapped = migrate_md(Path(a.file).read_text(encoding="utf-8"))
            out = "# Converted from " + a.file + " by tempo_config.py migrate.\n"
            out += "# yaml-language-server: $schema=" + str(SCHEMA_PATH) + "\n"
            out += yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True, width=1000)
            for u in unmapped:
                out += f"# UNMAPPED (move by hand): {u}\n"
            sys.stdout.write(out)
            errs = validate(cfg, a.file + " (converted)")
            for e in errs:
                sys.stderr.write(e + "\n")
            return 1 if errs else 0

        if a.cmd == "notify-settings":
            try:
                cfg, info = resolve(a.repo)
            except ConfigError as e:
                sys.stderr.write(str(e) + "\n")
                return 1
            if info["_notify_errors"]:
                sys.stderr.write("\n".join(info["_notify_errors"]) + "\n")
                return 1
            for w in info["warnings"]:
                sys.stderr.write("WARN: " + w + "\n")
            warns = ["WARN: " + info["_notify_perm"]] if info.get("_notify_perm") else []
            warns += info["_notify_warns"]
            block = cfg.get("notify", {}) if a.reveal else redact_notify(cfg).get("notify", {})
            print(json.dumps({"notify": block, "files": info["files"], "sources": info["_notify_sources"],
                              "warnings": warns, "project": info.get("repo") or info.get("workspace"),
                              "slack_env": info["_slack_env"]},
                             indent=2, ensure_ascii=False))
            return 0

        if a.cmd == "notify-destinations":
            print(json.dumps(notify_destinations(), indent=2, ensure_ascii=False))
            return 0

        cfg, info = resolve(a.repo)
        for e in info["_notify_errors"]:  # every other command runs on without the file's layer
            sys.stderr.write(f"WARN: {e}; the notify file is ignored until fixed (tempo_config.py check)\n")
        for w in info["warnings"]:
            sys.stderr.write("WARN: " + w + "\n")

        if a.cmd == "resolve":
            moved = state_location_warning(cfg, info.get("repo") or Path(a.repo).resolve())
            if moved:
                sys.stderr.write("WARN: " + moved + "\n")
            doc = {"config": redact_notify(cfg), "sources": {k: v for k, v in info.items() if not k.startswith("_")}}
            if a.format == "json":
                print(json.dumps(doc, indent=2, ensure_ascii=False))
            else:
                sys.stdout.write(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=1000))
            return 0

        if a.cmd == "names":
            git, pr = cfg["git"], cfg["pr"]
            ticket = a.ticket if a.ticket and not LOCAL_ID.fullmatch(a.ticket) else None
            slug = slugify(a.slug)
            ref = ticket or slug or a.branch
            if not ref:
                print("names: no ticket key and no --slug. Pass --slug <a few words on the change>; "
                      "a local task id never names a branch.", file=sys.stderr)
                return 1
            # The repo's convention: the config when a file sets the branch, else its remote branches' words.
            types = {k: str(v).strip("/") for k, v in (git.get("branch_types") or {}).items()}
            set_by_file = any("branch" in ((layer.get("git") or {})) for kind, layer in info["_layers"] if kind != "default")
            if set_by_file or types:
                convention = "config"
            else:
                types = remote_branch_types(info.get("repo") or a.repo)
                convention = ("remote branches: " + ", ".join(f"{w}/ for {t}" for t, w in sorted(types.items()))
                              if types else "default {type}/{ticket}")
            # {task} is kept for old configs and means the same as {ticket} here.
            vals = {"ticket": ref, "task": ref, "slug": slug or ref, "type": types.get(a.type, a.type)}
            branch = a.branch or fill(git["branch"], vals) + (f"-{a.suffix}" if a.suffix else "")
            if branch.startswith(LOCAL_PREFIX) and not a.branch:
                print(f"names: git.branch makes '{branch}'. The task branch is pushed and opens the PR, and "
                      f"'{LOCAL_PREFIX}' names local work branches only. Set git.branch to the repo's convention "
                      "or '{type}/{ticket}'.", file=sys.stderr)
                return 1
            if not ticket and not a.branch:
                # A slug is not unique the way a ticket key is: never reuse a branch someone already has.
                n, base = 2, branch
                while branch_taken(info.get("repo") or a.repo, branch):
                    branch, n = f"{base}-{n}", n + 1
            vals["branch"] = branch
            vals["name"] = branch.split("/", 1)[1] if "/" in branch else branch  # feat/AV-1 -> AV-1
            text = {"ticket": ticket or "", "task": ticket or "", "slug": slug or ""}
            out = {"type": a.type, "ticket": ticket, "slug": slug, "branch": branch, "integration_branch": branch,
                   "branch_convention": convention,
                   "local_only": branch.startswith(LOCAL_PREFIX),
                   "repro_branch": local_name(fill(git["repro_branch"], vals)),
                   "work_order_branches": {f"WO-{w:02d}": local_name(fill(git["work_order_branch"], {**vals, "nn": f"{w:02d}"})) for w in a.wo},
                   "worktree_root": git["worktree_root"],
                   "commit_message": tidy(fill(git["commit"]["message"], text)),
                   "commit_language": git["commit"].get("language"),
                   "commit_extra_args": git["commit"].get("extra_args", []),
                   "pr_title": tidy(fill(pr["title"], text)), "pr_language": pr.get("language"),
                   "pr_base": pr.get("base"), "pr_draft": pr.get("draft"), "pr_tool": pr.get("tool"),
                   "language": cfg.get("language")}
            print(json.dumps(out, indent=2, ensure_ascii=False)); return 0

        if a.cmd == "cmd":
            commands = cfg.get("commands") or {}
            command = commands.get(a.name)
            if a.name == "test_one" and commands.get("test_local"):
                command = commands["test_local"]  # what only CI can run is not run here
            if command is None:
                print(f"NIL: command '{a.name}' is not set", file=sys.stderr); return 1
            vals = dict(v.split("=", 1) for v in a.var)
            print(env_prefix(cfg.get("env")) + fill(command, vals)); return 0

        if a.cmd == "qa":
            q = cfg.get("qa") or {}
            live = q.get("live", True)
            surfaces = q.get("surfaces") or []
            if not surfaces and (cfg.get("commands") or {}).get("run_app"):
                surfaces = [{"name": "app", "kind": "cli", "start": cfg["commands"]["run_app"]}]  # configs from before qa:
            if live and not surfaces:
                print("NIL: no qa.surfaces and no commands.run_app: QA cannot run the product", file=sys.stderr)
                for lim in q.get("limitations") or []:
                    print(f"LIMIT: {lim['name']}: {lim['why']}", file=sys.stderr)
                return 1
            want = {s["name"] for s in surfaces if a.paths is None or not s.get("paths")
                    or any(_matches(f, pat) for f in a.paths for pat in s["paths"])}
            for s in reversed(surfaces):  # needs point backwards (lint), so one reverse pass pulls them all in
                if s["name"] in want:
                    want |= set(s.get("needs") or [])
            env = env_prefix(cfg.get("env"))
            out = [{**s, **{k: env + s[k] for k in ("start", "stop", "health", "screenshot") if s.get(k)}}
                   for s in surfaces if s["name"] in want]
            res = {"live": live, "surfaces": out, "accounts": q.get("accounts") or [],
                   "seed": env + q["seed"] if q.get("seed") else None}
            if q.get("limitations"):  # only when set: a config without them prints what it printed before
                res["limitations"] = q["limitations"]
            print(json.dumps(res, indent=2, ensure_ascii=False)); return 0

        if a.cmd == "targets":
            files = None
            for tg in cfg.get("targets") or []:
                run = tg.get("run", "critical" if tg.get("advisory") else "routine")
                if run == "ci":
                    continue  # never on this machine, /tempo:verify included: the PR's CI runs it
                if not (a.critical or a.full) and (run == "critical" or (run == "final" and not (a.final or a.fix))):
                    continue
                tail = "\tadvisory" if tg.get("advisory") else ""
                full = f"{tg['name']}\t{env_prefix(cfg.get('env'))}{tg['command']}{tail}"
                if not a.verify:  # no step of a task runs a whole suite
                    full = f"{tg['name']}\t# DEFERRED whole suite{tail}"
                if a.paths is None:
                    print(full); continue
                hit = [f for f in a.paths if any(_matches(f, pat) for pat in tg["paths"])]
                if not hit:
                    continue
                if a.full or not tg.get("scoped_command"):
                    print(full); continue
                if files is None:
                    files = tracked_files(info["repo"] or a.repo, a.ref)
                try:
                    runs, unmapped, many = scoped_runs(tg, hit, files, info["repo"] or a.repo, a.ref)
                except tempo_affected.Fail as e:
                    raise ConfigError(str(e))
                for pkg, tests in runs:
                    cmd = fill(tg["scoped_command"], {"package": pkg or ".", "tests": " ".join(shlex.quote(t) for t in tests)})
                    print(f"{tg['name']}\t{env_prefix(cfg.get('env'))}{cmd}{tail}")
                for f, n in many.items():
                    print(f"{tg['name']}\t# SKIPPED {n} test files that import {f}{tail}")
                if unmapped:
                    print(f"{tg['name']}\t# NO-TESTS for {len(unmapped)} changed file(s): {' '.join(unmapped[:10])}"
                          f"{' ...' if len(unmapped) > 10 else ''}{tail}")
            return 0

        if a.cmd == "bars":
            if no_code_change(cfg, a.paths):  # nothing a build, lint or test reads
                print("BARS: NONE  WHY: no code paths (docs only)")
                return 0
            print("BARS: AFFECTED  WHY: code changed")
            why = build_reason(cfg, a.paths)
            if why:
                print(f"BUILD: {why}")
            tests = cfg.get("tests") or {}
            for f in tests.get("always") or []:
                print(f"ALWAYS: {f}")
            for f in dict.fromkeys(f for e in tests.get("when") or [] if any(_matches(p, g) for p in a.paths for g in e["paths"])
                                   for f in ([e["run"]] if isinstance(e["run"], str) else e["run"])):
                print(f"WHEN: {f}")
            slow = tests.get("slow") or []
            if slow and a.paths:
                # a slow file counts when it changed or when its source (foo.dart -> foo_test.dart) did
                runs, _, _ = scoped_runs({}, a.paths, tracked_files(info["repo"] or a.repo) + slow)
                hit = set(a.paths) | {f"{pkg}/{t}" if pkg else t for pkg, ts in runs for t in ts}
                for f in slow:
                    if f in hit:
                        print(f"SLOW: {f}")
            return 0

        if a.cmd == "pr-size":
            try:
                lines, files = pr_size(info["repo"] or a.repo or ".", a.base, a.head)
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                print(f"PR-SIZE: UNKNOWN {e}")
                return 0
            top = [(cfg.get("pr") or {}).get(k, 0) for k in ("review_max_lines", "review_max_files")]
            over = any(m and n > m for n, m in zip((lines, files), top))
            print(f"PR-SIZE: {'OVER' if over else 'OK'}  LINES: {lines} of {top[0] or 'off'}  FILES: {files} of {top[1] or 'off'}")
            return 0

        if a.cmd == "landed":
            cwd = info.get("repo") or a.repo
            items = [(label, find_ticket(cfg, text)[0]) for label, _, text in (i.partition("=") for i in a.item)]
            items = [(label, key) for label, key in items if key]
            try:
                items = items if _run(["git", "remote"], cwd).strip() else []
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                items = []  # a workspace root: its repos are named by no ticket
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                found = [(label, got) for (label, _), got in
                         zip(items, pool.map(lambda x: landed(cfg, cwd, x[1], a.skip), items)) if got]
            for label, (word, text) in found:
                print(f"{word}: {label} {text}")
            return 3 if any(word == "LANDED" for _, (word, _) in found) else 0

        if a.cmd == "dupes":
            cwd = info.get("repo") or a.repo
            prs, heads = None, None
            try:
                prs = json.loads(_run(["gh", "pr", "list", "--state", "all", "--limit", "200", "--search", a.ticket,
                                       "--json", "number,headRefName,url,title,state"], cwd) or "[]")
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
                print(f"WARN: open PRs not checked: gh did not answer ({e})")
            try:
                heads = _run(["git", "ls-remote", "--heads", "origin"], cwd)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
                print(f"WARN: remote branches not checked: origin did not answer ({e})")
            found = find_dupes(a.ticket, a.branch, prs or [], heads or "")
            for line in found:
                print(line)
            return 3 if found else 0

        if a.cmd == "teardown":
            print("\n".join(teardown_steps(cfg, Path(a.worktree))) or "# no worktree teardown configured"); return 0

        if a.cmd == "setup":
            steps = setup_steps(cfg, Path(info["repo"] or "."), Path(a.worktree))
            print("\n".join(steps) if steps else "# no worktree setup configured"); return 0

        if a.cmd == "docs":
            docs, repo = cfg.get("docs") or {}, info["repo"]
            if a.ref and not repo:
                raise ConfigError("docs --ref: not inside a git repository; a workspace root runs docs without --ref")
            if repo and a.ref:  # the legacy rule reads the commit's docs/index.md too
                default_home(docs, *((LEGACY_HOME, True) if legacy_home(repo, a.ref) else (DEFAULT_HOME, False)))
            files = expand_docs(docs, repo, a.ref)
            tree = DocTree(repo, a.ref)
            for src in (cfg.get("docs") or {}).get("sources", []):
                for pat in src["paths"]:
                    p = Path(src["root"]) / pat
                    if not pat.startswith("re:") and not any(ch in pat for ch in "*?[") and not (tree.is_file(p) or tree.is_dir(p)):
                        sys.stderr.write(f"WARN: docs path not found{' in ' + a.ref if a.ref else ''}: {p}\n")
            home, adr = (docs.get("home"), docs.get("adr")) if repo else (None, None)
            place, local = home_place(repo, home) if home else (None, False)
            active = bool(home) and home_active(repo, home, a.ref)
            layers = []  # root first: the workspace's, the repo's, then the package's own .tempo/docs
            ws = Path(info["workspace"]) / DEFAULT_HOME if info.get("workspace") else None
            if ws and ws.is_dir():
                layers.append({"role": "workspace", "home_abs": str(ws), "active": home_active(ws.parent.parent, DEFAULT_HOME)})
            if home:
                layers.append({"role": "repo", "home_abs": str(place), "active": active})
            pkg = Path(info["package"]) / DEFAULT_HOME if info.get("package") else None
            if pkg and pkg.is_dir() and pkg.resolve() != (place.resolve() if place else None):
                layers.append({"role": "package", "home_abs": str(pkg), "active": home_active(pkg.parent.parent, DEFAULT_HOME)})
            extra = lambda role: [f.resolve() for l in layers if l["role"] == role and l["active"]
                                  for f in _walk_docs(Path(l["home_abs"]))]
            files = list(dict.fromkeys(extra("workspace") + files + extra("package")))  # an ACTIVE layer's docs too
            if a.format == "json":
                start = Path(a.repo or ".").resolve()
                scope = start.relative_to(Path(repo)).as_posix() if repo and start.is_relative_to(Path(repo)) else ""
                print(json.dumps({"rules": docs["rules"], "files": [str(f) for f in files], "home": home, "adr": adr,
                                  "adr_areas": docs.get("adr_areas", []) if repo else [],
                                  "home_active": active, "update": docs.get("update", True),
                                  "home_abs": str(place) if place else None, "home_local": local,
                                  "adr_abs": str(home_place(repo, adr)[0]) if adr else None,
                                  "scope": "" if scope == "." else scope, "legacy_home": bool(docs.get("legacy_home")),
                                  "layers": layers}, indent=2, ensure_ascii=False))
            else:
                print("\n".join(str(f) for f in files))
            return 0

        if a.cmd == "keys":
            rows = key_rows(cfg, info, a.prefixes)
            if a.prefixes and not rows:
                print(f"keys: no config key matches {' '.join(a.prefixes)}", file=sys.stderr); return 1
            if info.get("_user_config"):
                print(f"NOTE: user config: {info['_user_config']}", file=sys.stderr)
            if a.format == "json":
                print(json.dumps(rows, indent=2, ensure_ascii=False)); return 0
            for r in rows:
                v = json.dumps(r["value"], ensure_ascii=False)
                v = v if len(v) <= 100 else v[:97] + "..."
                print("\t".join([r["key"], v, r["file"], r["source"] or "-", r["flag"] or "-"]))
            return 0

        if a.cmd == "record":
            print("\n".join(record_keys(cfg, info, a.keys, a.source, a.note))); return 0

        if a.cmd == "ticket" and a.key:
            code, text = read_ticket(cfg, info.get("repo") or a.repo, a.key)
            print(text); return code

        if a.cmd == "ci-rules":
            rules = ci_rules(cfg)
            text = json.dumps(rules, ensure_ascii=False, indent=1) + "\n"
            if not a.out:
                print(text, end=""); return 0
            Path(a.out).parent.mkdir(parents=True, exist_ok=True)
            Path(a.out).write_text(text, encoding="utf-8")
            print(f"CI-RULES: {a.out}  reviewers {len(rules.get('reviewers') or [])}  ignored {len(rules.get('ignored_checks') or [])}")
            return 0

        if a.cmd == "ticket-news":
            code, text = ticket_news(cfg, info.get("repo") or a.repo, a.key, a.task, a.start, a.ack)
            print(text); return code

        if a.cmd == "ticket-comment":
            gate = sync_gate(a.task, "TICKET-COMMENT")
            if gate:
                print(gate[0]); return 0
            print(ticket_comment(cfg, info.get("repo") or a.repo, a.key, a.task, a.body_file)); return 0

        if a.cmd == "ticket-state":
            print(ticket_state(cfg, info.get("repo") or a.repo, a.task_id)); return 0

        if a.cmd == "ticket":
            if a.text is None:
                print("ticket: give a KEY to read, or --text <request> to find the ticket in", file=sys.stderr); return 2
            key, tr = find_ticket(cfg, a.text)
            print(f"TICKET: {key}\nTRACKER: {tr['type']}" if key else "TICKET: NONE"); return 0

        if a.cmd == "sync":
            gate = sync_gate(a.task, "SYNC") if a.task and not a.check else None
            out = [gate[0]] if gate else sync_ticket(cfg, info.get("repo") or a.repo, a.event, a.text, a.check, a.forward)
            code = 0
            if a.task and not a.check and (not gate or gate[1]):  # a state that could not be read records nothing
                code, line = record_sync(a.task, a.event, out)
                out.append(line)
            print("\n".join(out)); return code

        if a.cmd == "claim":
            items = [tuple(i.split("=", 1)) if "=" in i else (i, i) for i in a.item]
            print("\n".join(claim_tickets(cfg, info.get("repo") or a.repo, items, a.record, a.apart))); return 0

        if a.cmd == "unclaim":
            print("\n".join(unclaim_tickets(info.get("repo") or a.repo, a.record, a.item))); return 0

        if a.cmd == "repos":
            if not info.get("workspace"):
                print("NIL: no workspace file found", file=sys.stderr); return 1
            ws = load_yaml(Path(info["workspace"]) / WORKSPACE_FILE)
            for name in repo_order(ws):
                e = ws["repos"][name]
                deps = ", ".join(e.get("depends_on", []) or []) or "-"
                print(f"{name}\t{(Path(info['workspace']) / e['path']).resolve()}\tdepends_on: {deps}")
            return 0
        if a.cmd == "state-db":
            print(json.dumps(cfg["state"]["db"])); return 0
        if a.cmd == "validation":
            if not info.get("workspace"):
                print("NIL: no workspace file found", file=sys.stderr); return 1
            v = load_yaml(Path(info["workspace"]) / WORKSPACE_FILE).get("validation") or {}
            errs = []
            v = interpolate({k: v.get(k) or [] for k in ("steps", "teardown")},
                            {"workspace": info["workspace"], "repo": None}, "validation", errs)
            if errs:
                raise ConfigError("\n".join(errs))
            print(json.dumps({"root": info["workspace"], **v}, indent=2, ensure_ascii=False)); return 0
    except ConfigError as e:
        print(str(e)); print("FAIL"); return 1
    except ClaimsUnreadable as e:
        print(e, file=sys.stderr); return e.code
    return 1


if __name__ == "__main__":
    sys.exit(main())
