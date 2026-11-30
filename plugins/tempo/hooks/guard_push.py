#!/usr/bin/env python3
"""TEMPO guard: never push a tempo/ branch.

PreToolUse hook for Bash. Branches under tempo/ are TEMPO's local work branches
(work orders, repro). Up to 0.13.0 the task branch was tempo/<ticket> too and was
pushed, so remotes filled with tempo/... branches. The task branch now follows the
repo's convention (feat/..., fix/...), and this hook denies any `git push` whose
destination is under tempo/: a named refspec, `HEAD` or a bare push while a tempo/
branch is checked out, and `--all` or `--mirror` while a local tempo/ branch exists.
`git push origin tempo/x:feat/x` passes: the remote name is what counts. Leading
NAME=value words, wrapper commands with their options (`env -i`, `timeout 60`, `sudo -u x`,
`time`, `nice -n 5`, `nohup`, `command`, `exec`), `{ ... }` groups, `!`, `@` for HEAD and
`sh -c '...'` (`bash -lc` too) are read through; the line is split on ;, &&, ||, | and &
outside quotes. The branch is read from the repo `-C`, `--git-dir` or a leading `GIT_DIR=`
names. Anything it cannot read ($VAR refspecs) passes. Any error in the hook lets the
command through.
"""
import json
import os
import re
import shlex
import subprocess
import sys

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

PREFIX = "tempo/"
VALUE_OPTS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec", "--recurse-submodules"}
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}  # git's own options that take the next word
SHELLS = {"sh", "bash", "zsh", "dash"}
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# commands that run the rest of the line as a command, with their options that take the next word
WRAPPERS = {
    "env": {"-u", "--unset", "-C", "--chdir"},
    "sudo": {"-u", "-g", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "-R", "-h"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},  # then a duration word
    "nice": {"-n", "--adjustment"},
    "time": {"-f", "--format", "-o", "--output"},
    "exec": {"-a"},
    "nohup": set(), "command": set(), "builtin": set(),
}


def git(cwd, *args):
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=2)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def short(ref):
    ref = ref.lstrip("+")
    for p in ("refs/heads/", "refs/remotes/"):
        if ref.startswith(p):
            return ref[len(p):]
    return ref


def segments(command):
    """The simple commands of a command line: split on newlines (as bash reads lines), then on ;, &&, ||,
    |, & outside quotes. `(` and `)` come through as their own items, so a subshell's cd stays inside it.
    A line with an unclosed quote is skipped."""
    for line in command.split("\n"):
        lex = shlex.shlex(line, posix=True, punctuation_chars="();<>|&")
        lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""  # bash: "#" starts a comment only at a word start; treat it as text
        seg, target = [], False
        try:
            for tok in lex:
                if tok and set(tok) <= set("();<>|&"):
                    if set(tok) & set("<>"):  # a redirection: drop it, its fd (`2>`) and its target
                        if seg and seg[-1].isdigit():
                            seg.pop()
                        target = True
                        continue
                    yield seg
                    seg, target = [], False
                    yield from (c for c in tok if c in "()")
                    continue
                if target:
                    target = False
                else:
                    seg.append(tok)
        except ValueError:
            continue
        yield seg


def shell_command(words):
    """The command string of `sh -c CMD`, `bash -lc CMD` and the like, else None."""
    if os.path.basename(words[0]) not in SHELLS:
        return None
    for k, w in enumerate(words[1:-1], 1):
        if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", w):
            return words[k + 1]
    return None


def strip_prefixes(words):
    """The words after leading NAME=value words, wrapper commands (WRAPPERS) and their options, `{` and `!`,
    with the NAME=value pairs it passed."""
    env = {}
    while words:
        w = words[0]
        if ASSIGN.match(w):
            k, _, v = w.partition("=")
            env[k] = v
            words = words[1:]
        elif w in ("{", "!"):
            words = words[1:]
        elif os.path.basename(w) in WRAPPERS:
            name, opts, words = os.path.basename(w), WRAPPERS[os.path.basename(w)], words[1:]
            while words and words[0].startswith("-") and len(words[0]) > 1:
                done, w = words[0] == "--", words[0]
                words = words[2:] if w in opts else words[1:]
                if done:
                    break
            if name == "timeout" and words:
                words = words[1:]  # the duration
        else:
            break
    return words, env


def bad_pushes(command, cwd, depth=0):
    out, here, outer = [], cwd, []
    for words in segments(command):
        if words == "(":
            outer.append(here)
            continue
        if words == ")":
            here = outer.pop() if outer else here
            continue
        words, env = strip_prefixes(words)
        if not words:
            continue
        inner = shell_command(words)
        if inner is not None:
            if depth < 3:
                out += bad_pushes(inner, here, depth + 1)  # its own cd tracking, starting here
            continue
        if words[0] == "cd" and len(words) > 1 and "$" not in words[1]:
            here = os.path.realpath(os.path.join(here, os.path.expanduser(words[1])))
            continue
        if os.path.basename(words[0]) != "git":
            continue
        # git [-C dir] [-c k=v] [--git-dir d] push ...
        i, where, git_dir = 1, here, env.get("GIT_DIR")
        while i < len(words) and words[i].startswith("-"):
            if words[i].startswith("--git-dir="):
                git_dir = words[i].split("=", 1)[1]
            if words[i] in GIT_VALUE_OPTS and i + 1 < len(words):
                if words[i] == "-C":
                    where = os.path.realpath(os.path.join(where, os.path.expanduser(words[i + 1])))
                elif words[i] == "--git-dir":
                    git_dir = words[i + 1]
                i += 2
            else:
                i += 1
        base = []  # git resolves a relative --git-dir/GIT_DIR after every -C
        if git_dir and "$" not in git_dir and "`" not in git_dir:
            base = ["--git-dir", os.path.join(where, os.path.expanduser(git_dir))]
        if i >= len(words) or words[i] != "push":
            continue
        args, flags, j = [], set(), i + 1
        while j < len(words):
            w = words[j]
            if w in VALUE_OPTS:
                j += 2
                continue
            if w.startswith("-"):
                flags.add(w.split("=", 1)[0])
            else:
                args.append(w)
            j += 1
        if "--delete" in flags or "-d" in flags:
            continue  # removing a pushed tempo/ branch is the cleanup, not the problem
        if flags & {"--all", "--mirror", "--branches"}:
            local = [b for b in git(where, *base, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() if b.startswith(PREFIX)]
            if local:
                out.append(f"--all would push {', '.join(local[:3])}")
            continue
        refspecs = args[1:]
        if not refspecs:
            refspecs = ["HEAD"]
        for spec in refspecs:
            if "$" in spec or "`" in spec:
                continue
            src, _, dst = spec.partition(":")
            dst = short(dst or src)
            if dst in ("HEAD", "@"):
                dst = git(where, *base, "rev-parse", "--abbrev-ref", "HEAD")
            if dst.startswith(PREFIX):
                out.append(dst)
    return out


def main():
    try:
        data = json.load(sys.stdin)
        command = (data.get("tool_input") or {}).get("command") or ""
        if not re.search(r"\bpush\b", command):
            return 0
        cwd = os.path.realpath(data.get("cwd") or os.getcwd())
        bad = bad_pushes(command, cwd)
    except Exception:
        return 0
    if bad:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "TEMPO guard: not pushing " + ", ".join(bad[:3]) + ". Branches under tempo/ are local work branches "
                "and never go to a remote. Push only the task branch, named by `tempo_config.py names` after the "
                "repo's convention (feat/..., fix/...). If the task branch itself is under tempo/, rename it first "
                "(orchestrator 3.12) and push the new name."
            ),
        }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
