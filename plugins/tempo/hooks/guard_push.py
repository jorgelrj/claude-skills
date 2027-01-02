#!/usr/bin/env python3
"""TEMPO guard: never push a tempo/ branch.

PreToolUse hook for Bash and PowerShell. Branches under tempo/ are TEMPO's local work branches
(work orders, repro). Up to 0.13.0 the task branch was tempo/<ticket> too and was
pushed, so remotes filled with tempo/... branches. The task branch now follows the
repo's convention (feat/..., fix/...), and this hook denies any `git push` whose
destination is under tempo/: a named refspec, `HEAD` or a bare push while a tempo/
branch is checked out, and `--all` or `--mirror` while a local tempo/ branch exists.
Outside a TEMPO session `git push origin tempo/x:feat/x` passes: the remote name is what counts. Leading
NAME=value words, wrapper commands with their options (`env -i`, `env -S '...'`, `timeout 60`,
`sudo -u x`, `time`, `nice -n 5`, `nohup`, `command`, `exec`, `xargs -n 1`), `find ... -exec`,
`{ ... }` groups, `!`, `@` for HEAD and `sh -c '...'` (`bash -lc` too) are read through; the
line is split on ;, &&, ||, | and & outside quotes. A quoted string that runs over several lines (a
multi-line --body) is one word and the body of a heredoc is skipped: neither is a command. The branch is read from the repo the push
runs in: earlier `cd`s, `env -C`/`sudo -D`, `-C`, `--git-dir`, and a `GIT_DIR=` set before the
git word or exported earlier in the line (`export GIT_DIR=`, `GIT_DIR=x; export GIT_DIR`,
`unset GIT_DIR`). Under `find -execdir`/`-okdir` the directory is each found one, so a push whose
destination rests on it (HEAD, @, a bare push, --all) is denied. A push `xargs` appends words to
(no -I/-i) that names a remote has unknown refspecs and is not read as a bare push. Outside a TEMPO session
anything else it cannot read ($VAR refspecs, refspecs xargs appends) passes.

In a TEMPO session (the session's Claude Code process has registered a task that is still open, see
tempo_procs.py; orchestrator 5.6) it also denies a push whose destination is a base branch (the open tasks'
`base_branch`, which is `git.base_branch` at init, and origin's default branch; `heads/main` too, and `--all`
or `--branches` while a local base branch exists, a `*` or bare `:` refspec, a bare push with
push.default=matching), a force push other than `--force-with-lease` (`--force`, `-f`, `--mirror`, a `+`
refspec), and every remote delete, tempo/ branches included (`--delete`, `-d`, `:x`, `--prune`: HARD-TO-UNDO).
`gh pr merge` is not guarded: when Jorge says to merge a PR, the session merges it, and the forge's branch protection
and the permission rules decide whether it may. Outside a TEMPO session, only the tempo/ rule holds: pushing to a base
branch, force-pushing and deleting branches stay Jorge's own. In a TEMPO session it also denies a push it cannot fully
read: a word of it (remote, refspecs, -C, --git-dir, GIT_DIR, env -C) or an earlier cd or exported GIT_DIR that
holds `$` or a backtick, and any push under xargs (-I/-i too). A `--force-with-lease` value and `-o` values
do not decide where the push goes and are not checked, so the lease push of 3.12.1.3 can take its SHA from
`$(gh pr view ...)`. A `$(...)` is one word of its command, and the command inside it is read on its own. TEMPO's own pushes name the remote, branch and
directory literally. It also denies a tempo/ source pushed under another name (`tempo/x:feat/x`, `HEAD:feat/x`
on a tempo/ branch). Long options are read as git reads them: a unique prefix (`--dele`) is the
option. The session lookup runs only once a push is found, and a failed lookup reads as no
session, so the tempo/ rule still holds. `gh api` calls and `remote.<name>.push` mappings are not read.

`gh stack push`, `submit`, `sync` and `link` push too (the gh-stack extension) and are read in the same places. The
first three do not name their branches: a TEMPO session refuses them, and outside one they are refused while a local
tempo/ branch exists (or under `find -execdir` without `--git-dir`). The branches `link` names are judged as the
refspecs of a `git push` (PR numbers, PR URLs and the `--base` value are not branches to push), and a TEMPO session
refuses a `link` it cannot fully read. With `--help` or `-h` and every other `gh stack` command, nothing is pushed.
The names `gh stack alias` makes and `gh extension exec` are not read.

A command of the PowerShell tool is first turned into such shell lines by read_powershell.py; the rules are the same.

Fail-open, by choice: any other error inside the hook (a crash while reading the command) lets the command through,
so a broken hook never blocks every Bash command. Forge branch protection is the backstop (docs/safety.md). When the
store cannot be read, the rules of a TEMPO session are off and the hook says so, with why, in a systemMessage.
"""
import functools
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
KEYWORDS = {"{", "!", "if", "then", "else", "elif", "do", "while", "until"}  # read through: the command follows
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
# git push's long options: git takes any unique prefix of one (--dele is --delete)
PUSH_LONG = ["--all", "--branches", "--mirror", "--delete", "--tags", "--follow-tags", "--no-follow-tags", "--dry-run",
             "--porcelain", "--force", "--force-with-lease", "--no-force-with-lease", "--force-if-includes",
             "--no-force-if-includes", "--prune", "--no-prune", "--verbose", "--quiet", "--progress", "--no-progress",
             "--set-upstream", "--thin", "--no-thin", "--atomic", "--no-atomic", "--signed", "--no-signed", "--verify",
             "--no-verify", "--recurse-submodules", "--no-recurse-submodules", "--push-option", "--repo",
             "--receive-pack", "--exec", "--ipv4", "--ipv6"]
PUSH = re.compile(r"\bpush\b")
MAY_PUSH = re.compile(r"\b(push|stack)\b")  # git push, or a gh stack command
GH_REPO_OPTS = {"-R", "--repo"}  # gh's options that take the next word
STACK_VALUE_OPTS = GH_REPO_OPTS | {"--remote", "--base"}
UNREADABLE = ("a push the guard cannot fully read ($VAR or a backtick in a word or the directory it runs "
              "in, or xargs); write the remote, branch and directory out")
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "orchestrator", "scripts")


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


def long_opt(w):
    """A push option as git reads it: an unambiguous prefix of a long option is that option."""
    name, eq, val = w.partition("=")
    hits = [o for o in PUSH_LONG if o.startswith(name)]
    return (hits[0] if name not in PUSH_LONG and len(hits) == 1 else name) + eq + val


def short(ref):
    ref = ref.lstrip("+")
    for p in ("refs/heads/", "refs/remotes/", "heads/"):  # git reads a bare heads/x as refs/heads/x
        if ref.startswith(p):
            return ref[len(p):]
    return ref


def tokens(text):
    lex = shlex.shlex(text, posix=True, punctuation_chars="();<>|&")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""  # bash: "#" starts a comment only at a word start; treat it as text
    return list(lex)


def uncomment(line, q=None):
    """line without its shell comment (a # that starts a word outside quotes, to the line's end), and the
    quote (' or ") still open at its end, or "\\" when it ends in an unquoted backslash (a line
    continuation). q: the quote open at its start."""
    i = 0
    while i < len(line):
        c = line[i]
        if q == "'":
            q = None if c == "'" else q
        elif q == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                q = None
        elif c == "\\":
            if i == len(line) - 1:
                return line[:-1], "\\"
            i += 1
        elif c in "'\"":
            q = c
        elif c == "#" and (i == 0 or line[i - 1] in " \t;&|()<>"):
            return line[:i], None
        i += 1
    return line, q


UNCLOSED = 20


def substitutions(text):
    """text with each $(...) outside single quotes replaced by the word $_, and the commands they hold, so
    the words after one stay in the command (`--force-with-lease=b:$(gh ...) origin b`). One whose closing
    parenthesis cannot be found is left as it is; after UNCLOSED of those no more are looked for, as each one is a scan
    to the end and the spawn check waits behind this one (guard_bash.py)."""
    out, inner, i, q, unclosed = [], [], 0, None, 0
    while i < len(text):
        c = text[i]
        if q == "'":
            q = None if c == "'" else q
        elif c == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        elif c == "'" and q is None:
            q = c
        elif c == '"':
            q = None if q == '"' else '"'
        elif c == "$" and text[i + 1:i + 2] == "(" and unclosed < UNCLOSED:
            depth, j, qq = 0, i + 1, None
            while j < len(text):
                d = text[j]
                if qq:
                    if d == qq:
                        qq = None
                    elif d == "\\" and qq == '"':
                        j += 1
                elif d in "'\"":
                    qq = d
                elif d == "(":
                    depth += 1
                elif d == ")":
                    depth -= 1
                    if not depth:
                        break
                j += 1
            if j < len(text):
                inner.append(text[i + 2:j])
                out.append("$_")
                i = j + 1
                continue
            unclosed += 1
        out.append(c)
        i += 1
    return "".join(out), inner


def unread_words(raw):
    """The words whose $ or backtick makes a push unreadable: all but a lease value and push options, which
    do not decide where the push goes."""
    keep, skip = [], False
    for w in raw:
        lw = long_opt(w) if w.startswith("--") else w
        if skip or lw.startswith(("--force-with-lease=", "--push-option=")):
            skip = False
        elif lw in ("-o", "--push-option") or re.fullmatch(r"-[A-Za-z]*o", w):
            skip = True  # -o takes the next word
        elif not re.fullmatch(r"-[A-Za-z]*o.+", w):  # -o<value>
            keep.append(w)
    return keep


def segments(command):
    """The simple commands of a command line: split on newlines (as bash reads lines), then on ;, &&, ||,
    |, & outside quotes. `(` and `)` come through as their own items, so a subshell's cd stays inside it.
    A quote still open at a line's end takes in the next lines up to where it closes, so a multi-line
    --body is one word, and the body lines of a heredoc (<<EOF ... EOF) are skipped: neither is a command.
    A heredoc on a line that runs a shell reading stdin (`bash <<EOF`, `cat <<EOF | sh`) is a script: its
    body lines are read as commands.
    Comments are dropped first, so an apostrophe in one opens no quote. A line whose quote never closes is
    skipped."""
    lines, k, heredocs = command.split("\n"), 0, []  # heredocs: (delimiter, tabs stripped) still to read
    while k < len(lines):
        if heredocs:
            delim, tabs = heredocs[0]
            if (lines[k].lstrip("\t") if tabs else lines[k]) == delim:
                heredocs.pop(0)
            k += 1
            continue
        text, q = "", None
        for e in range(k, len(lines)):
            line, q = uncomment(lines[e], None if q == "\\" else q)
            text += line if q == "\\" else line + "\n"  # bash drops a backslash-newline
            if q is None:
                break
        try:
            if q not in (None, "\\"):  # a continuation on the last line ends there
                raise ValueError("a quote that never closes")
            text, inner = substitutions(text.removesuffix("\n"))
            toks = tokens(text)
        except ValueError:
            k += 1  # skip the line, as bash fails on it
            continue
        k = e + 1
        for cmd in inner:  # a $(...) runs before the command that holds it, in a subshell
            yield "("
            yield from segments(cmd)
            yield ")"
        seg, target, mine, script = [], None, [], False  # mine: this line's heredocs
        for tok in toks + [";"]:
            if tok and set(tok) <= set("();<>|&"):
                if set(tok) & set("<>"):  # a redirection: drop it, its fd (`2>`) and its target
                    if seg and seg[-1].isdigit():
                        seg.pop()
                    target = tok
                    continue
                script = script or stdin_shell(seg)
                yield seg
                seg, target = [], None
                yield from (c for c in tok if c in "()")
                continue
            if target:
                if target == "<<":  # a heredoc: its body starts on the next line
                    mine.append((tok[1:], True) if tok.startswith("-") else (tok, False))
                target = None
            else:
                seg.append(tok)
        if not script:
            heredocs += mine


def stdin_shell(seg):
    """True when the simple command is a shell that reads its script from stdin (no -c)."""
    words = strip_prefixes(seg, None)[0]
    return bool(words) and os.path.basename(words[0]) in SHELLS and shell_command(words) is None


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
    -okdir): the first block naming push, else the first naming stack, else the first; (None, False) if there is none.
    segments() already split on `\\;`, so a later block starts its own segment with -exec."""
    blocks = []
    for k, w in enumerate(words):
        if w in FIND_EXEC:
            cmd = words[k + 1:]
            cmd = cmd[:next((n for n, x in enumerate(cmd) if x in (";", "+") or x in FIND_EXEC), len(cmd))]
            blocks.append((cmd, w.endswith("dir")))
    named = (b for pattern in (PUSH, MAY_PUSH) for b in blocks if pattern.search(" ".join(b[0])))
    return next(named, blocks[0] if blocks else (None, False))


def strip_prefixes(words, here):
    """The words after leading NAME=value words, wrapper commands (WRAPPERS) and their options, `find ... -exec`,
    `{` and `!`, with the NAME=value pairs it passed, the cwd an `env -C`/`sudo -D` moved to (None under
    `find -execdir`, where it is each found directory), whether xargs appends words to the command, and whether
    xargs runs it at all."""
    env, appended, xargs = {}, False, False
    while words:
        w, name = words[0], os.path.basename(words[0])
        if ASSIGN.match(w):
            k, _, v = w.partition("=")
            env[k] = v
            words = words[1:]
        elif w in KEYWORDS:
            words = words[1:]
        elif name == "find" or w in FIND_EXEC:
            words, per_dir = find_exec(words)
            if words is None:
                return [], env, here, appended, xargs
            if per_dir:
                here = None
        elif name in WRAPPERS:
            opts, words = WRAPPERS[name], words[1:]
            appended = appended or name == "xargs"
            xargs = xargs or name == "xargs"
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
    return words, env, here, appended, xargs


def tempo_bases(raw="", unreadable=None, limit=None):
    """The base branches of the open TEMPO tasks this session runs; None outside a TEMPO session. `raw`: the hook's
    input, for a run again on a fixed Python, which gets `limit` seconds. `unreadable`: a list that gets the error of
    each task whose state cannot be read."""
    sys.path.insert(0, SCRIPTS)
    import tempo_procs
    import tempo_state
    owner = tempo_procs.find_owner()
    if not owner:
        return None
    with tempo_state.short_waits():
        mine = tempo_state.hook_dirs(owner, raw, limit) or []
        read = [tempo_procs.task_status(d, stored=True, unreadable=unreadable) for d in mine]
    states = [s for st, s in read if st not in tempo_procs.ENDED | {"GONE", "UNKNOWN"}]
    return {s.get("base_branch") for s in states} - {None, "NIL"} if states else None


def session_bases(raw="", off=None, broke=None, limit=None):
    """tempo_bases(), or None when the lookup fails: the always-on tempo/ rule still runs. When the store cannot be
    read, or the state of a task, what the guard says of that goes into the list `off`, with whether another task's
    rules are on all the same. A lookup that crashes goes into the list `broke`."""
    unreadable, bases = [], None
    try:
        bases = tempo_bases(raw, unreadable, limit)
    except Exception as e:
        unreadable.append(e)
    tempo_state = sys.modules.get("tempo_state")
    if off is not None and unreadable and tempo_state and isinstance(unreadable[0], tempo_state.StoreError):
        off.append((tempo_state.hook_off(unreadable[0]), bases is not None))
    elif broke is not None and unreadable:
        broke.append(("push guard's TEMPO-session check", unreadable[0]))
    return bases


def repo_args(where, git_dir):
    """(the --git-dir arguments for git(), True when the repo is not known: each directory find -execdir runs in).
    git resolves a relative --git-dir/GIT_DIR after every -C."""
    base = []
    if git_dir and "$" not in git_dir and "`" not in git_dir and rel(where, git_dir):
        base = ["--git-dir", rel(where, git_dir)]
    return base, where is None and not base


def local_heads(where, base):
    return git(where, *base, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()


def with_default_branch(bases, where, base):
    return bases | {git(where, *base, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").partition("/")[2]} - {""}


def refspec_faults(refspecs, where, base, unknown, bases_here, deleting=False):
    """What is refused of the refspecs a push names. bases_here: the base branches in a TEMPO session, else None."""
    out, tempo = [], bases_here is not None

    def cur(name):
        return git(where, *base, "rev-parse", "--abbrev-ref", "HEAD") if name in ("HEAD", "@") else name

    for spec in refspecs:
        if "$" in spec or "`" in spec:
            continue
        if tempo and spec.startswith("+"):
            out.append(f"a force push ({spec}; only --force-with-lease)")
        src, _, dst = spec.partition(":")
        if tempo and ("*" in spec or not src.lstrip("+") and not dst):
            out.append(f"{spec} (a glob or matching refspec; it can push the base branch)")
            continue
        if deleting or (dst and not src.lstrip("+")):  # --delete x, or :x
            if tempo:
                out.append(f"a delete of {short(dst or src)} (a remote delete is Jorge's call)")
            continue  # outside a session: removing a pushed tempo/ branch is the cleanup, not the problem
        src, dst = short(src), short(dst or src)
        if unknown and (dst in ("HEAD", "@") or tempo and src in ("HEAD", "@")):
            out.append("HEAD under find -execdir (the branch of each found directory)")
            continue
        dst = cur(dst)
        if dst.startswith(PREFIX):
            out.append(dst)
        elif tempo and cur(src).startswith(PREFIX):
            out.append(f"{cur(src)} pushed as {dst}")
        elif tempo and dst in bases_here:
            out.append(f"{dst}, the base branch")
    return out


def stack_command(words):
    """(the subcommand, the words after it) of a `gh stack` command that pushes, else (None, [])."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GH_REPO_OPTS else 1
    if i >= len(words) or words[i] != "stack" or {"--help", "-h"} & set(words):
        return None, []
    i += 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in STACK_VALUE_OPTS else 1
    if i >= len(words) or words[i] not in ("push", "submit", "sync", "link"):
        return None, []
    return words[i], words[i + 1:]


def stack_link_words(words):
    """(the branches `gh stack link` is given, the values of --remote) from its words: the flags, the values of
    --base and --remote, PR numbers and PR URLs are not branches."""
    branches, remotes, option = [], [], None
    for w in words:
        if option:
            remotes += [w] if option == "--remote" else []
            option = None
        elif w.startswith("-"):
            name, eq, value = w.partition("=")
            if name == "--remote" and eq:
                remotes.append(value)
            elif name in ("--base", "--remote") and not eq:
                option = name
        elif not (w.isdigit() or re.match(r"https?://", w)):
            branches.append(w)
    return branches, remotes


def bad_stack_push(sub, where, base, unknown, tempo):
    """What is refused of `gh stack push`, `submit` and `sync`, which do not name the branches they push."""
    local = []
    if not tempo:
        if unknown:
            return [f"gh stack {sub} under find -execdir (each found directory's tempo/ branches)"]
        local = [b for b in local_heads(where, base) if b.startswith(PREFIX)]
        if not local:
            return []
    entry = (f"gh stack {sub} (it does not name the branches it pushes; push each branch by name with "
             "`git push --force-with-lease origin <branch>`")
    if sub == "submit":
        entry += ", then link the pull requests with `tempo_stack.py link --prs A,B`"
    if local:
        entry += f"; local: {', '.join(local[:3])}"
    return [entry + ")"]


def bad_pushes(command, cwd, depth=0, gd=None, bases=None, dyn=False):
    """cwd None: each directory find -execdir runs in. gd: the GIT_DIR exported earlier in the line.
    dyn: an earlier cd went to a path the guard cannot read ($VAR, a backtick).
    bases: the base branches in a TEMPO session (tempo_bases), None outside one, or a function that returns
    them, called only once a push is found."""
    out, here, outer, sv = [], cwd, [], None  # sv: a GIT_DIR shell variable not exported (yet)
    for words in segments(command):
        if words == "(":
            outer.append((here, gd, sv, dyn))
            continue
        if words == ")":
            here, gd, sv, dyn = outer.pop() if outer else (here, gd, sv, dyn)
            continue
        raw = words
        words, env, where, appended, xargs = strip_prefixes(words, here)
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
                out += bad_pushes(inner, where, depth + 1, env.get("GIT_DIR", gd), bases, dyn)  # its own cd tracking, starting here
            continue
        if words[0] == "cd" and len(words) > 1:
            if "$" in words[1] or "`" in words[1]:
                dyn = True
            else:
                here = rel(here, words[1])
            continue
        if os.path.basename(words[0]) == "gh":
            stack, rest = stack_command(words)
            if not stack:
                continue
            bases = bases() if callable(bases) else bases
            tempo = bases is not None
            git_dir = env.get("GIT_DIR", gd)
            base, unknown = repo_args(where, git_dir)
            if stack != "link":
                out += bad_stack_push(stack, where, base, unknown, tempo)
                continue
            branches, remotes = stack_link_words(rest)
            before = [w for w in raw if w not in words]  # NAME=value words and wrappers: env -C $DIR, GIT_DIR=$G
            read = branches + remotes + before + [git_dir or "", gd or ""]
            if tempo and (xargs or dyn or any("$" in w or "`" in w for w in read)):
                out.append(UNREADABLE)
                continue
            out += refspec_faults(branches, where, base, unknown,
                                  with_default_branch(bases, where, base) if tempo else None)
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
        base, unknown = repo_args(where, git_dir)  # unknown: under find -execdir, each found directory
        if i >= len(words) or words[i] != "push":
            continue
        bases = bases() if callable(bases) else bases
        tempo = bases is not None
        if tempo and (xargs or dyn or any("$" in w or "`" in w for w in unread_words(raw) + [gd or ""])):
            out.append(UNREADABLE)
            continue
        args, flags, j = [], set(), i + 1
        while j < len(words):
            w = long_opt(words[j]) if words[j].startswith("--") else words[j]
            if w in VALUE_OPTS:
                j += 2
                continue
            if w.startswith("-"):
                flags.add(w.split("=", 1)[0])
            else:
                args.append(w)
            j += 1
        shorts = set()  # the letters of short flag groups (-uf), up to -o, which takes the rest
        for f in flags:
            if not f.startswith("--"):
                shorts |= set(f[1:].partition("o")[0])
        if tempo and (flags & {"--force", "--mirror"} or "f" in shorts):
            out.append("a force push (--force, -f or --mirror; only --force-with-lease)")
        deleting = "--delete" in flags or "d" in shorts
        if tempo and "--prune" in flags:
            out.append("a delete of remote branches (--prune)")
        if tempo:
            bases_here = with_default_branch(bases, where, base)
        if flags & {"--all", "--mirror", "--branches"}:
            if unknown:
                out.append("--all under find -execdir (each found directory's tempo/ branches)")
                continue
            heads = local_heads(where, base)
            local = [b for b in heads if b.startswith(PREFIX)]
            if local:
                out.append(f"--all would push {', '.join(local[:3])}")
            if tempo and bases_here & set(heads):
                out.append(f"--all would push {', '.join(sorted(bases_here & set(heads)))}, the base branch")
            continue
        refspecs = args[1:]
        if not refspecs and not (appended and args):  # remote written, xargs appends the refspecs: unknown
            refspecs = ["HEAD"]  # (no remote written either: stdin may hold only the remote, so fail closed)
            if tempo and git(where, *base, "config", "push.default") == "matching":
                out.append("a bare push with push.default=matching (it pushes the base branch too)")
        out += refspec_faults(refspecs, where, base, unknown, bases_here if tempo else None, deleting)
    return out


def check(raw, broke=None, limit=None):
    """What the guard says of the hook's input `raw`: the object to print, or None. `broke`: a list that gets what
    crashed; the command then goes through. `limit`: the seconds a run again on a fixed Python gets.
    tempo_state.Reran goes through: that run printed the answer."""
    off = []  # what to say when the store cannot be read
    try:
        data = json.loads(raw)
        command = (data.get("tool_input") or {}).get("command") or ""
        powershell = data.get("tool_name") == "PowerShell"
        if not powershell and not re.search(r"\b(push|merge|stack)\b", command):
            return None
    except Exception:
        return None
    try:
        if powershell:  # its pushes, as the shell lines read below; an escape or -EncodedCommand can hide the word
            sys.path.insert(0, HERE)
            import read_powershell
            command = read_powershell.Reading(command).shell
            if not MAY_PUSH.search(command):
                return None
        cwd = os.path.realpath(data.get("cwd") or os.getcwd())
        bad = bad_pushes(command, cwd, bases=functools.cache(functools.partial(session_bases, raw, off, broke, limit)))
    except Exception as e:
        if broke is not None:
            broke.append(("push guard", e))
        return None
    said, guarded = off[0] if off else ({}, False)
    if bad and guarded:  # another task's rules deny it: nothing to add
        said = {}
    if bad:
        return {**said, "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "TEMPO guard: refused " + "; ".join(bad[:3]) + ". Branches under tempo/ are local work branches "
                "and never go to a remote. In a TEMPO task, TEMPO never merges a PR on its own (only when Jorge says to merge it), never pushes to the base branch, "
                "force-pushes only the task branch, with --force-with-lease, never deletes a remote branch, and writes the "
                "remote, branch and directory of a push out (no $VAR, backtick or xargs) "
                "(orchestrator 5.6). Push only the task "
                "branch, named by `tempo_config.py names` after the repo's convention (feat/..., fix/...). If the task "
                "branch itself is under tempo/, rename it first (orchestrator 3.12) and push the new name. For anything "
                "else here, raise HARD-TO-UNDO with the exact command for Jorge to run. Never work around this hook."
            ),
        }}
    return said or None


def main():
    try:
        raw = sys.stdin.read()
    except Exception:
        return 0
    try:
        out = check(raw)
    except BaseException as again:
        tempo_state = sys.modules.get("tempo_state")
        if not (tempo_state and isinstance(again, tempo_state.Reran)):
            raise
        return again.code
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
