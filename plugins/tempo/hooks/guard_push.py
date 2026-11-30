#!/usr/bin/env python3
"""TEMPO guard: never push a tempo/ branch.

PreToolUse hook for Bash. Branches under tempo/ are TEMPO's local work branches
(work orders, repro). Up to 0.13.0 the task branch was tempo/<ticket> too and was
pushed, so remotes filled with tempo/... branches. The task branch now follows the
repo's convention (feat/..., fix/...), and this hook denies any `git push` whose
destination is under tempo/: a named refspec, `HEAD` or a bare push while a tempo/
branch is checked out, and `--all` or `--mirror` while a local tempo/ branch exists.
`git push origin tempo/x:feat/x` passes: the remote name is what counts. Leading
NAME=value words, wrapper commands with their options (`env -i`, `env -S '...'`, `timeout 60`,
`sudo -u x`, `time`, `nice -n 5`, `nohup`, `command`, `exec`, `xargs -n 1`), `find ... -exec`,
`{ ... }` groups, `!`, `@` for HEAD and `sh -c '...'` (`bash -lc` too) are read through; the
line is split on ;, &&, ||, | and & outside quotes. The branch is read from the repo the push
runs in: earlier `cd`s, `env -C`/`sudo -D`, `-C`, `--git-dir`, and a `GIT_DIR=` set before the
git word or exported earlier in the line (`export GIT_DIR=`, `GIT_DIR=x; export GIT_DIR`,
`unset GIT_DIR`). Under `find -execdir`/`-okdir` the directory is each found one, so a push whose
destination rests on it (HEAD, @, a bare push, --all) is denied. A push `xargs` appends words to
(no -I/-i) that names a remote has unknown refspecs and is not read as a bare push. Anything else it cannot read
($VAR refspecs) passes. Any error in the hook lets the command through.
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
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "sudo": {"-u", "-g", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "-R", "-h"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},  # then a duration word
    "nice": {"-n", "--adjustment"},
    "time": {"-f", "--format", "-o", "--output"},
    "exec": {"-a"},
    "xargs": {"-a", "--arg-file", "-d", "--delimiter", "-E", "-I", "-L", "--max-lines", "-n", "--max-args",
              "-P", "--max-procs", "-s", "--max-chars", "--process-slot-var"},
    "nohup": set(), "command": set(), "builtin": set(),
}
CHDIR = {("env", "-C"), ("env", "--chdir"), ("sudo", "-D"), ("sudo", "--chdir")}  # wrapper options that move the cwd
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
PUSH = re.compile(r"\bpush\b")


def rel(where, path):
    """path resolved against where; None when where is unknown (None) and path is relative."""
    path = os.path.expanduser(path)
    if os.path.isabs(path):
        return os.path.realpath(path)
    return os.path.realpath(os.path.join(where, path)) if where is not None else None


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


def find_exec(words):
    """The command of `find ... -exec CMD ... ;|+` and whether it runs in each found directory (-execdir,
    -okdir): the first block naming push, else the first; (None, False) if there is none. segments() already
    split on `\\;`, so a later block starts its own segment with -exec."""
    blocks = []
    for k, w in enumerate(words):
        if w in FIND_EXEC:
            cmd = words[k + 1:]
            cmd = cmd[:next((n for n, x in enumerate(cmd) if x in (";", "+") or x in FIND_EXEC), len(cmd))]
            blocks.append((cmd, w.endswith("dir")))
    return next((b for b in blocks if PUSH.search(" ".join(b[0]))), blocks[0] if blocks else (None, False))


def strip_prefixes(words, here):
    """The words after leading NAME=value words, wrapper commands (WRAPPERS) and their options, `find ... -exec`,
    `{` and `!`, with the NAME=value pairs it passed, the cwd an `env -C`/`sudo -D` moved to (None under
    `find -execdir`, where it is each found directory), and whether xargs appends words to the command."""
    env, appended = {}, False
    while words:
        w, name = words[0], os.path.basename(words[0])
        if ASSIGN.match(w):
            k, _, v = w.partition("=")
            env[k] = v
            words = words[1:]
        elif w in ("{", "!"):
            words = words[1:]
        elif name == "find" or w in FIND_EXEC:
            words, per_dir = find_exec(words)
            if words is None:
                return [], env, here, appended
            if per_dir:
                here = None
        elif name in WRAPPERS:
            opts, words = WRAPPERS[name], words[1:]
            appended = appended or name == "xargs"
            while words and words[0].startswith("-") and len(words[0]) > 1:
                w = words[0]
                if w == "--":
                    words = words[1:]
                    break
                opt, val, words = w, None, words[1:]
                if w.startswith("--"):
                    opt, eq, val = w.partition("=")
                    if not eq:
                        val = words.pop(0) if opt in opts and words else None
                    if name == "xargs" and opt == "--replace":
                        appended = False
                else:  # a group of short flags (-iC dir, -n1, -Eu bob): a value option takes the rest or the next word
                    k = next((k for k in range(1, len(w)) if "-" + w[k] in opts), None)
                    if name == "xargs" and set(w[1:(k or len(w) - 1) + 1]) & {"I", "i"}:
                        appended = False  # -I/-i: input replaces {}, nothing is appended
                    if k is not None:
                        opt, val = "-" + w[k], w[k + 1:]
                        if not val:
                            val = words.pop(0) if words else None
                if val is None:
                    continue
                if (name, opt) in CHDIR and "$" not in val:
                    here = rel(here, val)
                elif name == "env" and opt in ("-S", "--split-string"):
                    try:
                        words = shlex.split(val) + words
                    except ValueError:
                        pass
                    break
            if name == "timeout" and words:
                words = words[1:]  # the duration
        else:
            break
    return words, env, here, appended


def bad_pushes(command, cwd, depth=0, gd=None):
    """cwd None: each directory find -execdir runs in. gd: the GIT_DIR exported earlier in the line."""
    out, here, outer, sv = [], cwd, [], None  # sv: a GIT_DIR shell variable not exported (yet)
    for words in segments(command):
        if words == "(":
            outer.append((here, gd, sv))
            continue
        if words == ")":
            here, gd, sv = outer.pop() if outer else (here, gd, sv)
            continue
        words, env, where, appended = strip_prefixes(words, here)
        if not words:
            if "GIT_DIR" in env:  # a bare assignment: git sees it only once exported
                if gd is not None:
                    gd = env["GIT_DIR"]
                else:
                    sv = env["GIT_DIR"]
            continue
        if words[0] == "export":
            for w in words[1:]:
                if w.startswith("GIT_DIR="):
                    gd = w.split("=", 1)[1]
                elif w == "GIT_DIR" and sv is not None:
                    gd = sv
            continue
        if words[0] == "unset" and "GIT_DIR" in words:
            gd = sv = None
            continue
        inner = shell_command(words)
        if inner is not None:
            if depth < 3:
                out += bad_pushes(inner, where, depth + 1, env.get("GIT_DIR", gd))  # its own cd tracking, starting here
            continue
        if words[0] == "cd" and len(words) > 1 and "$" not in words[1]:
            here = rel(here, words[1])
            continue
        if os.path.basename(words[0]) != "git":
            continue
        # git [-C dir] [-c k=v] [--git-dir d] push ...
        i, git_dir = 1, env.get("GIT_DIR", gd)
        while i < len(words) and words[i].startswith("-"):
            if words[i].startswith("--git-dir="):
                git_dir = words[i].split("=", 1)[1]
            elif words[i].startswith("-C") and len(words[i]) > 2:
                where = rel(where, words[i][2:])
            if words[i] in GIT_VALUE_OPTS and i + 1 < len(words):
                if words[i] == "-C":
                    where = rel(where, words[i + 1])
                elif words[i] == "--git-dir":
                    git_dir = words[i + 1]
                i += 2
            else:
                i += 1
        base = []  # git resolves a relative --git-dir/GIT_DIR after every -C
        if git_dir and "$" not in git_dir and "`" not in git_dir and rel(where, git_dir):
            base = ["--git-dir", rel(where, git_dir)]
        unknown = where is None and not base  # under find -execdir: the repo is each found directory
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
            if unknown:
                out.append("--all under find -execdir (each found directory's tempo/ branches)")
                continue
            local = [b for b in git(where, *base, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() if b.startswith(PREFIX)]
            if local:
                out.append(f"--all would push {', '.join(local[:3])}")
            continue
        refspecs = args[1:]
        if not refspecs and not (appended and args):  # remote written, xargs appends the refspecs: unknown
            refspecs = ["HEAD"]  # (no remote written either: stdin may hold only the remote, so fail closed)
        for spec in refspecs:
            if "$" in spec or "`" in spec:
                continue
            src, _, dst = spec.partition(":")
            dst = short(dst or src)
            if dst in ("HEAD", "@"):
                if unknown:
                    out.append("HEAD under find -execdir (the branch of each found directory)")
                    continue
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
