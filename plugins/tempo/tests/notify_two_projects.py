#!/usr/bin/env python3
"""Fixture for the per-project Slack destinations: two projects that share one machine, a dev fixture for QA and the
Live lines of the notify orders. Standard library only; every secret is a fixture value.

  python3 notify_two_projects.py --root <dir> --base http://127.0.0.1:<port> --at "<YYYY-MM-DD HH:MM>" [--legacy] [--envref]

Writes under <root>:
  notify.yaml (mode 600)   pushover {user_key: uQA, app_token: aQA}, quiet_hours 22:00-07:00 and slack_destinations
                           acme -> <base>/hooks/A, beta -> <base>/hooks/B, ws -> <base>/hooks/W.
                           --legacy adds the top-level slack block -> <base>/hooks/L;
                           --envref sets beta's webhook_url to ${env:QA_HOOK_B}
  a b c d e f              git repos naming acme, beta, none, acme, nope (unknown) and default
  w                        a workspace (not a git repo) whose defaults name ws, with git repos x (none), y (beta) and z
                           (config.local.yaml holds an inline webhook -> <base>/hooks/Z)
  a b c d each hold a task T-A .. T-D waiting on a question since --at, registered in <root>/cache
  bad-notify.yaml, bad-repo/.tempo/config.yaml, broken.yaml   inputs the checks must refuse (no real secret in them)
and prints the export lines: TEMPO_CACHE, TEMPO_NOTIFY_FILE, TEMPO_PUSHOVER_API, TEMPO_SLACK_API and PATH
(<root>/bin first, for the banner stubs `notify_standin.py --write-stubs` writes there).
"""
import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, os.pardir, "skills", "orchestrator", "scripts", "tempo_state.py")
REPOS = (("a", "acme"), ("b", "beta"), ("c", None), ("d", "acme"), ("e", "nope"), ("f", "default"))
TASKS = (("a", "T-A"), ("b", "T-B"), ("c", "T-C"), ("d", "T-D"))


def put(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def git_init(path):
    os.makedirs(path, exist_ok=True)
    subprocess.run(["git", "init", "-q", path], check=True)


def repo_config(name=None):
    if not name:
        return "version: 1\n"
    return f"version: 1\nnotify:\n  slack: {{destination: {name}}}\n"


def notify_yaml(base, legacy, envref):
    beta = "${env:QA_HOOK_B}" if envref else f"{base}/hooks/B"
    text = ("pushover: {user_key: uQA, app_token: aQA}\n"
            "quiet_hours: {start: \"22:00\", end: \"07:00\"}\n"
            "slack_destinations:\n"
            f"  acme: {{webhook_url: \"{base}/hooks/A\"}}\n"
            f"  beta: {{webhook_url: \"{beta}\"}}\n"
            f"  ws: {{webhook_url: \"{base}/hooks/W\"}}\n")
    if legacy:
        text += f"slack: {{webhook_url: \"{base}/hooks/L\"}}\n"
    return text


def wait_task(root, repo, task, at, env):
    d = os.path.join(root, repo, ".tempo", task)
    shutil.rmtree(d, ignore_errors=True)  # a rerun on the same root starts the task again
    os.makedirs(d, exist_ok=True)
    state = [sys.executable, os.path.abspath(STATE)]
    run = lambda *a: subprocess.run([*state, *a], capture_output=True, text=True, env=env)
    for args in (("init", d, "--task", task, "--flow", "FEATURE", "--title", f"Task {task}", "--base-branch", "main",
                  "--base-commit", "abc"),):
        r = run(*args)
        if r.returncode:
            sys.exit(f"notify_two_projects: tempo_state {args[0]} failed: {r.stderr.strip() or r.stdout.strip()}")
    put(os.path.join(d, "esc-1.md"),
        "# Escalation\n\n## 1. Question\n\nWhich of the two ways should the thing take?\n\n"
        "## 4. Options\n\n- (a) the short way\n- (b) the long way\n\n## 5. Recommendation\n\n(a): it is short.\n")
    r = run("wait", d, "esc-1.md")
    if r.returncode:
        sys.exit(f"notify_two_projects: tempo_state wait failed: {r.stderr.strip() or r.stdout.strip()}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", required=True)
    ap.add_argument("--base", required=True, help="the stand-in's base URL, e.g. http://127.0.0.1:8765")
    ap.add_argument("--at", required=True, help="when the tasks began to wait, YYYY-MM-DD HH:MM")
    ap.add_argument("--legacy", action="store_true", help="add the top-level slack block (the destination default)")
    ap.add_argument("--envref", action="store_true", help="beta's webhook_url is ${env:QA_HOOK_B}")
    a = ap.parse_args()
    if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", a.at):
        sys.exit('notify_two_projects: --at is "YYYY-MM-DD HH:MM"')
    root, base = os.path.abspath(a.root), a.base.rstrip("/")
    os.makedirs(root, exist_ok=True)
    cache = os.path.join(root, "cache")
    notify = os.path.join(root, "notify.yaml")
    put(notify, notify_yaml(base, a.legacy, a.envref), 0o600)

    for name, dest in REPOS:
        git_init(os.path.join(root, name))
        put(os.path.join(root, name, ".tempo", "config.yaml"), repo_config(dest))

    ws = os.path.join(root, "w")
    put(os.path.join(ws, ".tempo", "workspace.yaml"),
        "version: 1\nworkspace: {name: w}\ndefaults:\n  notify:\n    slack: {destination: ws}\n"
        "repos:\n  x: {path: x}\n  y: {path: y}\n  z: {path: z}\n")
    for child, dest in (("x", None), ("y", "beta"), ("z", None)):
        git_init(os.path.join(ws, child))
        put(os.path.join(ws, child, ".tempo", "config.yaml"), repo_config(dest))
    put(os.path.join(ws, "z", ".tempo", "config.local.yaml"),
        f"notify:\n  slack: {{webhook_url: \"{base}/hooks/Z\"}}\n")

    # inputs the checks refuse; the secrets in them are fixture values
    put(os.path.join(root, "bad-notify.yaml"),
        "slack_destinations:\n"
        f"  \"bad name\": {{webhook_url: \"{base}/hooks/SECRET\"}}\n"
        f"  acme: {{webhook_url: \"{base}/hooks/SECRET\", colour: red}}\n", 0o600)
    put(os.path.join(root, "bad-repo", ".tempo", "config.yaml"),
        "version: 1\nnotify:\n  slack_destinations:\n    acme: {}\n")
    put(os.path.join(root, "broken.yaml"), "slack_destinations: [\n", 0o600)

    env = {**os.environ, "TEMPO_CACHE": cache, "TEMPO_NOTIFY": "0", "TEMPO_NOTIFY_NOW": a.at, "TEMPO_NOTIFY_FILE": notify}
    os.makedirs(cache, exist_ok=True)
    for repo, task in TASKS:
        wait_task(root, repo, task, a.at, env)

    bindir = os.path.join(root, "bin")
    os.makedirs(bindir, exist_ok=True)
    for line in (("TEMPO_CACHE", cache), ("TEMPO_NOTIFY_FILE", notify), ("TEMPO_PUSHOVER_API", base),
                 ("TEMPO_SLACK_API", base), ("PATH", bindir + os.pathsep + os.environ.get("PATH", ""))):
        print(f"export {line[0]}={shlex.quote(line[1])}")


if __name__ == "__main__":
    main()
