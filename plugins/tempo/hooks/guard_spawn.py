#!/usr/bin/env python3
"""TEMPO guard: in a session running a TEMPO task, long-lived processes go through tempo_procs.py.

PreToolUse hook for Bash and PowerShell. On 2026-10-30 a QA agent's `nohup emulator ...` (8.3 GB),
helper-launched Java services and `nest --watch` watchers outlived their sessions by
up to 42 hours and pushed the Mac into 11 GB of swap. A process started with nohup,
setsid, disown, a trailing `&`, or the Bash tool's run_in_background escapes every
teardown. In a TEMPO session (the session's Claude Code process has registered a task
that is still open, see tempo_procs.py) this hook denies such a command with a reason
that gives the exact `tempo_procs.py start` line instead. Commands through
tempo_procs.py or tempo_run.py pass, and so does a command with TEMPO_ALLOW_DETACH=1
in it (something Jorge asked for outside the task). TEMPO's background watchers (tempo_state.py watch,
tempo_ci.py watch and settle, the fleet watcher `tempo_fleet.py status --wait` or `--watch`, the campaign watcher
`tempo_campaign.py status --wait` or `--watch`) pass only when one is the whole command; a `cd <path> &&` before it, a
`2>&1` after it and a line break escaped with a backslash do no harm and pass too. Any other command around a watcher is
denied with the watcher's own short form.

A task counts as open from its claim, before `init` writes state.json: only an ended or removed one does not.

It also denies pkill, killall and a kill fed by pgrep. They stop processes by name anywhere on the machine,
and several TEMPO tasks share it: on 2026-11-11 a builder ran `pkill -f flutter_tester`
to cancel its own test run, and two seconds later the commands of three other tasks'
agents died. A run is cancelled with `tempo_run.py stop <ID>`, a service with
`tempo_procs.py stop`. TEMPO_ALLOW_KILL=1 in the command lets one through.

It also denies an rm whose path holds a shell variable that is not guarded with ${NAME:?}:
`F=...; rm -f $F/*.pdf`. Claude Code's own check stops such a command with a permission
prompt ("Dangerous rm operation on possibly-empty variable path"), which reaches Jorge, not
the agent, and on 2026-11-30 a QA agent's run stopped on it again and again (issue #132).
The hook runs first and its deny reason tells the agent how to rewrite it, so Jorge never sees it.
An rm whose path starts with a variable that this same command assigns is denied too, ${NAME:?} or not: Claude Code
follows the assignment and prompts all the same (#307, #257). The reason says to use the literal absolute path: create
the folder in one call and remove it in a later one, or leave it (a browser profile is deleted, not left).

It also denies a zsh expansion flag (`${(f)VAR}`) outside single quotes, comments and quoted heredoc bodies. Claude Code
cannot read one and stops with a permission prompt (#307). The reason gives a `while read -r` rewrite. A nested zsh
expansion (`${${D}%/}`, `${$(cmd)%/}`) prompts too, also in the script of a `zsh -c`, and is denied the same way (#319).

It also denies a `sh -c` script (bash, zsh, dash, ksh) that holds a zsh flag or a quote inside a quoted `${...}` when the
command names rm anywhere, even as text in a heredoc: Claude Code then prompts "This shell -c script runs rm and could
not be checked", though nothing is removed (#319: a judge's probe stopped a worker). The reason says to run the script
from a file, which does not prompt.

It also denies running a shell variable that this same command set to several words:
`C="uv run --quiet .../tempo_config.py"; $C check`. zsh does not split a variable into words, so the call fails
with "no such file or directory"; the orchestrator kept doing it despite its SKILL's rule (issue #176), often in its
first config call, before any task is registered. So a value that names a TEMPO script (tempo_*.py) is denied in
every session; any other value only in a TEMPO session, since under bash the command works. The reason says to
write the command out in full. `${=C}`, `eval` and a variable used as an argument pass.

It also denies `cd X && rm -rf *` (a recursive rm or rmdir of an unquoted glob after an earlier cd or pushd). Claude Code
cannot follow the cd, so it stops the rm with its "Dangerous rm operation" prompt even under bypassPermissions, and an
unattended worker waits on Jorge (issue #235; a worker reset a scratch repo this way). The reason says to use a fresh
`mktemp -d` folder removed in a later call by its literal absolute path. TEMPO_ALLOW_RM=1 in the command lets one through.

It also denies a command that waits on standard input nobody feeds: `cat > f` or `tee f` with no pipe, heredoc or `<`, and
a bare `read`. The Bash tool's stdin never ends, so the command hangs until its timeout, moves to the background and
stays there after the task is done (issue #285: a builder lost 2 minutes and the session never went idle).

It also denies `tempo_run.py wait <ID> && ...`: that wait exits 0 while the run still goes on, so what follows would start
without a result (#357).

Of a command of the PowerShell tool only detached starts are checked, as read_powershell.py finds them: `Start-Process`
without `-Wait`, `Start-Job`, `Start-ThreadJob`, `-AsJob`, a trailing `&`, `cmd /c start`, [Diagnostics.Process]::Start,
a Win32_Process Create and run_in_background. The other rules are about POSIX shells.

Outside TEMPO sessions it does nothing else. Any error in the hook lets the command through. When the store cannot be read,
it also says that the guard is off, and why.
"""
import collections
import json
import os
import re
import shlex
import sys

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "orchestrator", "scripts").replace(os.sep, "/")  # pasted into bash
WORDS = re.compile(r"(^|[;&|(\s])(nohup|setsid|disown)(\s|;|$)")
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
AMP = re.compile(r"(?<![&>|<])&(?![&>])")
WATCH = re.compile(r"""[^;&|`$()<>\n]*(?:tempo_state\.py["']?\s+watch|tempo_ci\.py["']?\s+(?:watch|settle)|tempo_fleet\.py["']?\s+status|tempo_campaign\.py["']?\s+status)\s[^;&|`$()<>\n]*""")
WATCHER = re.compile(r"""tempo_(?:(ci\.py["']?\s+watch)|ci\.py["']?\s+settle|state\.py["']?\s+watch|(?:fleet|campaign)\.py["']?\s+status\b[^;&|\n]*\s--(?:wait|watch))\b""")
CD_FIRST = re.compile(r"""cd\s+(?:'[^'\n]*'|"[^"$`\\\n]*"|[^\s;&|`$()<>'"\\*?\[]+)\s*&&\s*""")


def only_a_watch(command):
    """The command is one TEMPO watcher and nothing else that runs."""
    one = re.sub(r"\\\r?\n", " ", command.strip())
    one = re.sub(r"\s+2>&1$", "", CD_FIRST.sub("", one, count=1) if CD_FIRST.match(one) else one)
    return bool(WATCH.fullmatch(quoted_parens_hidden(one + " ")))


# pkill, killall, and the same thing spelled with pgrep: kill $(pgrep ...), kill `pgrep ...`, pgrep ... | xargs kill
# Only where a command starts (line start, after ; & | ( $( or a backtick, also behind sudo or xargs): a grep for
# the word, a file name or a message that mentions it is not a kill.
KILLS = re.compile(r"(^|[;&|(\n`])\s*(sudo\s+|xargs\s+(-\S+\s+)*)?(pkill|killall)(\s|$)|\bkill\b[^;&|]*(\$\(|`)\s*pgrep\b|\bpgrep\b[^;&]*\|\s*xargs\b[^;&|]*\bkill\b")

# `tempo_run.py wait ID` exits 0 while the run still goes on, so nothing may follow it with &&.
WAIT_THEN = re.compile(r"""tempo_run\.py["']?(?:\s+--task\s+\S+)*\s+wait\s(?:[^;&|\n]|>&[\d-]|&>|\|&?(?!\|))*&&""")


def quoted_parens_hidden(command):
    """command with the parentheses inside quotes replaced: a quoted `Program Files (x86)` interpreter is a path, not
    a subshell."""
    return QUOTED.sub(lambda m: m[0].replace("(", "_").replace(")", "_"), command)


_NAME = r"\w\.(?:md|markdown|txt|rst|log)"
NOTE_FILE = rf"""("[\w./~+@%${{}} -]*{_NAME}"|'[\w./~+@% -]*{_NAME}'|[\w./~+@%${{}}-]*{_NAME})"""
NOTE = re.compile(rf"""(?:^|.*[;&]\s*)(?:cat\s*>>?\s*{NOTE_FILE}\s*<<-?\s*(['"])(\w+)\2|cat\s*<<-?\s*(['"])(\w+)\4\s*>>?\s*{NOTE_FILE}|tee\s+(?:-a\s+)?{NOTE_FILE}\s*<<-?\s*(['"])(\w+)\8(?:\s*>\s*/dev/null)?)\s*""")


def _blank_notes(command):
    """The command without the text that a line ending in one `cat` or `tee` writes to a note (.md, .txt, .rst, .log) from
    a heredoc with a quoted delimiter: that text is no command. Any other body may be run and stays, and so does that of a
    note which the same command names again."""
    lines, k = command.split("\n"), 0
    while k < len(lines):
        m = NOTE.fullmatch(lines[k]) if lines[k].count("<<") == 1 else None
        k += 1
        end = next((i for i in range(k, len(lines)) if lines[i].strip() == (m[3] or m[5] or m[9])), None) if m else None
        if end is None:
            continue
        bare = lambda x: re.sub(r"[{}\"']", "", x)  # noqa: E731 - `$F.txt` and "${F}.txt" are one name
        name = os.path.basename(bare(m[1] or m[6] or m[7]))
        if name not in bare("\n".join(lines[:k - 1] + lines[end + 1:])) and bare(lines[k - 1]).count(name) == 1:
            lines[k:end] = [""] * (end - k)
            k = end + 1
    return "\n".join(lines)


def detaches(command):
    command = _blank_notes(command)
    if WORDS.search(command):
        return True
    bare = QUOTED.sub("''", command)
    return bool(AMP.search(bare))


# What Claude Code's own check looks at (read from its source, 2.1.332): rm and rmdir by basename, after shell
# keywords, VAR=x assignments and wrapper commands with their options; find -exec rm; the script of sh/bash -c.
# A path counts when it starts with an expansion and a / follows ($F/x, "${F}"/x, $1/x). ${F:?} stops the shell
# when F is empty, so it does not count there. A path that starts with a variable the command itself assigns counts
# whatever follows it and however it is guarded. Heredoc bodies, redirect targets and single-quoted words are not paths.
ASSIGN = re.compile(r"[A-Za-z_]\w*(\[[^\]]*\])?\+?=")
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "coproc"}
WRAPPERS = {"sudo", "doas", "exec", "command", "env", "nice", "nohup", "busybox", "time", "timeout", "stdbuf",
            "setsid", "ionice", "pkexec", "runuser", "xargs"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
HEREDOC = re.compile(r"""(?<!<)<<-?(?!<)\s*(['"]?)([A-Za-z_][\w.-]*)\1""")
LEAD = re.compile(r"""\$(?:\{([^}]*)\}|[A-Za-z_]\w*|[0-9@*#?$!-])/""")
GUARDED = re.compile(r"""(?:[A-Za-z_]\w*(?:\[[^\]]*\])?|[0-9]+|[@*#?$!-]):\?""")
VAR_LEAD = re.compile(r"\$(?:\{[=~^]*\$)*\{?[=~^]*([A-Za-z_]\w*)")  # zsh: $=D, ${~D}, ${^D}, ${${D}%/}


def _blank_heredocs(text):
    """Blank heredoc bodies, but only up to a terminator that is there: a << that is a shift or sits in quotes
    has none, and must not hide the rest of the command."""
    lines, out, end = text.split("\n"), [], None
    last = {x.strip(): k for k, x in enumerate(lines)}
    for line in lines:
        if end is not None:
            out.append("")
            if line.strip() == end:
                end = None
            continue
        out.append(line)
        m = HEREDOC.search(line)
        if m and last.get(m.group(2), -1) >= len(out):
            end = m.group(2)
    return "\n".join(out)


def _commands(text, closed=None, cut=None, bash=False):
    """Split a shell text into simple commands, each a list of raw words (quotes kept). With a set as `closed`, adds
    the index of each command that ended at a ) with no ( before it: a case pattern (`a)`, `$X)`). With a set as
    `cut`, adds the index of each command that ended at an unquoted $( or backtick. `bash` is the reading (_scan),
    which says where strings and comments start and end."""
    cmds, words, word, i, n = [], [], "", 0, len(text)
    quote, depth = None, 0
    ends = {}  # where each " closes: a $(...) inside it has quotes of its own
    comments = _scan(text, bash, subs=[], ends=ends).comments

    def flush_word():
        nonlocal word
        if word:
            words.append(word)
        word = ""

    def flush_cmd():
        nonlocal words
        flush_word()
        if words:
            cmds.append(words)
        words = []

    while i < n:
        c = text[i]
        if quote in ("'", "$'"):
            word += c
            if quote == "$'" and c == "\\" and i + 1 < n:
                word += text[i + 1]
                i += 1
            elif c == "'":
                quote = None
        elif quote == '"':
            word += c
            if c == "\\" and i + 1 < n:
                word += text[i + 1]
                i += 1
            elif c == '"':
                quote = None
        elif c == "\\" and i + 1 < n:
            if text[i + 1] != "\n":
                word += c + text[i + 1]
            i += 1
        elif i in ends:
            word += text[i:ends[i] + 1]
            i = ends[i]
        elif c in "'\"":
            quote = c
            word += c
        elif i in comments:
            i = comments[i] - 1
        elif c in " \t":
            flush_word()
        elif c in ";&|\n()`":
            before = len(cmds)
            flush_cmd()
            if c == "`" and cut is not None and len(cmds) > before:
                cut.add(before)
            if c == "(":
                depth += 1
            elif c == ")" and depth:
                depth -= 1
            elif c == ")" and closed is not None and len(cmds) > before:
                closed.add(before)
        elif c == "$" and i + 1 < n and text[i + 1] == "'":
            quote = "$'"
            word += "$'"
            i += 1
        elif c == "$" and i + 1 < n and text[i + 1] == "(":
            before = len(cmds)
            flush_cmd()
            if cut is not None and len(cmds) > before:
                cut.add(before)
            depth += 1
            i += 1
        else:
            word += c
        i += 1
    flush_cmd()
    return cmds


def _unquote(word):
    if len(word) >= 2 and word[0] == word[-1] == "'":
        return word[1:-1]
    if len(word) >= 2 and word[0] == word[-1] == '"':
        return re.sub(r'\\([$"`\\])', r"\1", word[1:-1])
    return None


def _risky(word, expanded=False, assigned=frozenset()):
    if word.startswith("'") and not expanded:
        return False
    bare = word.replace('"', "").replace("'", "") if expanded else word.replace('"', "")
    m = LEAD.match(bare)
    if m and not (m.group(1) is not None and GUARDED.match(m.group(1))):
        return True
    v = VAR_LEAD.match(bare)
    return bool(v) and v.group(1) in assigned


def _expands(word):
    """True when the shell expands something in the word: $NAME, ${...}, $(...), a backtick, outside single quotes."""
    return "\0" in _shape(word) or bool(re.search(r"\$[=~^]", re.sub(r"'[^']*'", "", word)))


def _lead(words):
    """The index of the first word past the keywords and `function NAME` that open a simple command."""
    i = 0
    while i < len(words) and (words[i] in KEYWORDS or words[i] == "function"):
        i += 2 if words[i] == "function" else 1
    return i


def _assigned(cmds, cut=frozenset()):
    """The names the simple commands assign: NAME= and NAME+=, alone, before a command or after export, local, etc.,
    and the NAME of a `for NAME in` whose list holds an expansion (`cut`: the commands a $( or a backtick split)."""
    names = set()
    for k, words in enumerate(cmds):
        lead = loop = _lead(words)
        if words[loop:loop + 1] == ["for"] and words[loop + 2:loop + 3] == ["in"]:
            if k in cut or any(_expands(w) for w in words[loop + 3:]):
                names.add(words[loop + 1])
        declares = False
        for w in words[lead:]:
            if ASSIGN.match(w):
                names.add(NAME.match(w).group())
            elif w in DECLARE:
                declares = True
            elif not (declares or w in KEYWORDS):
                break
    return names


def _head(words):
    """The index of the word a simple command runs: past keywords, VAR=x assignments and wrappers with their options."""
    i, n = _lead(words), len(words)
    while i < n:
        w = words[i]
        if w in KEYWORDS or ASSIGN.match(w):
            i += 1
            continue
        if w in WRAPPERS:
            i += 1
            while i < n and (words[i].startswith("-") or re.fullmatch(r"[0-9.]+[smhd]?", words[i])):
                takes = re.fullmatch(r"-[A-Za-z]", words[i]) and i + 1 < n and not words[i + 1].startswith("-")
                i += 2 if takes and os.path.basename(words[i + 1].lstrip("\\")) not in ("rm", "rmdir", *SHELLS) else 1
            continue
        break
    return i


def _check(words, depth, expanded=False, assigned=frozenset()):
    i, n = _head(words), len(words)
    if i >= n:
        return None
    name = os.path.basename(words[i].lstrip("\\"))
    rest = words[i + 1:]
    if name in ("rm", "rmdir"):
        skip = False
        for w in rest:
            if skip:
                skip = False
                continue
            if re.fullmatch(r"[0-9]*(?:[<>]{1,2}|&>>?|>&|<&)", w):
                skip = True
                continue
            if re.match(r"[0-9]*(?:[<>]|&>)", w):
                continue
            if _risky(w, expanded, assigned):
                return " ".join(words[i:])
        return None
    if name == "trap" and depth < 3:
        script = next((x for x in rest if not x.startswith("-")), "")
        if _unquote(script) is None:
            return None
        return unguarded_rm(_unquote(script), depth + 1, expanded or script.startswith('"'), assigned)
    if name == "eval" and depth < 3:
        script = " ".join(x if _unquote(x) is None else _unquote(x) for x in rest)
        return unguarded_rm(script, depth + 1, expanded or any(x.startswith('"') for x in rest), assigned)
    if name == "find":
        for j, w in enumerate(rest):
            if w in ("-exec", "-execdir", "-ok", "-okdir"):
                sub = []
                for x in rest[j + 1:]:
                    if x in ("\\;", "';'", '";"', "+"):
                        break
                    sub.append(x)
                hit = _check(sub, depth, expanded, assigned)
                if hit:
                    return hit
        return None
    if name in SHELLS and depth < 3:
        for j, w in enumerate(rest[:-1]):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", w):
                script = _unquote(rest[j + 1])
                if script is not None:
                    return unguarded_rm(script, depth + 1, expanded or rest[j + 1].startswith('"'), assigned)
    return None


def unguarded_rm(command, depth=0, expanded=False, assigned=frozenset()):
    """The first rm or rmdir (with its arguments) whose path starts with an unguarded variable, or with one the command
    assigns (`assigned`: those of the scripts around this one), or None."""
    readings, text, parsed = _readings(command), _blank_heredocs(command), []
    for bash in readings:
        cut = set()
        cmds = _commands(text, cut=cut, bash=bash)
        assigned = assigned | _assigned(cmds, cut)
        parsed.append(cmds)
    for cmds in parsed:
        for words in cmds:
            hit = _check(words, depth, expanded, assigned)
            if hit:
                return hit
    if depth < 3:  # _commands keeps a double-quoted word whole, and blanks a heredoc body
        for bash in readings:
            for script in _quoted_substitutions(command, bash):
                hit = unguarded_rm(script, depth + 1, expanded, assigned)
                if hit:
                    return hit
    return None


def _unquoted_glob(word):
    """True when the word holds *, ? or [ outside quotes and outside `${...}` and `$NAME` expansions (a quoted glob is not expanded, and Claude Code lets it be)."""
    bare = re.sub(r"\$\{[^}]*\}|\$[A-Za-z_]\w*|\$[0-9@*#?$!-]", "", QUOTED.sub("", re.sub(r"\\.", "", word)))
    return bool(re.search(r"[*?\[]", bare))


def _recursive(args):
    for w in args:
        if w == "--":
            break
        if w == "--recursive" or re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*", w):
            return True
    return False


def _cd_glob(command, depth, seen_cd):
    seen_after = False
    for bash in _readings(command):
        seen = list(seen_cd)
        hit = _cd_glob_reading(_commands(_blank_heredocs(command), bash=bash), depth, seen)
        if hit:
            return hit
        seen_after = seen_after or seen[0]
    seen_cd[0] = seen_after
    return None


def _cd_glob_reading(cmds, depth, seen_cd):
    for words in cmds:
        i = _head(words)
        if i >= len(words):
            continue
        name = os.path.basename(words[i].lstrip("\\"))
        rest = words[i + 1:]
        if name in ("cd", "pushd"):
            seen_cd[0] = True
        elif name in ("rm", "rmdir"):
            if seen_cd[0] and _recursive(rest) and any(not w.startswith("-") and _unquoted_glob(w) for w in rest):
                return " ".join(words[i:])
        elif name == "eval" and depth < 3:
            script = " ".join(x if _unquote(x) is None else _unquote(x) for x in rest)
            hit = _cd_glob(script, depth + 1, seen_cd)
            if hit:
                return hit
        elif name in SHELLS and depth < 3:
            for j, w in enumerate(rest[:-1]):
                if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", w):
                    script = _unquote(rest[j + 1])
                    if script is not None:
                        hit = _cd_glob(script, depth + 1, seen_cd)
                        if hit:
                            return hit
                    break
    return None


def cd_rm_glob(command):
    """The first recursive rm or rmdir (with its arguments) of an unquoted glob that follows a cd or pushd in the same
    command, or None. Claude Code cannot follow the cd, so it stops `cd r && rm -rf *` with a prompt (#235)."""
    return _cd_glob(command, 0, [False])


FLAG_HEREDOC = re.compile(r"""<<-?[ \t]*(\\?)(['"]?)([A-Za-z_][\w.-]*)\2""")


QUOTED_BRACE = '"}'  # a ${...} inside double quotes
QUOTES = ('"', "<<", QUOTED_BRACE)  # the contexts that are quoted text
GLOB_FLAG = re.compile(r"#(?:q[^)\s]*|[A-Za-z][\w,.]*)\)")  # after a (: (#i), (#q.), not a comment


# flag: the first `${(...)...}`, `${${...}...}` or `${$(...)...}` the shell would expand, or None. requote: a `"` sits
# inside a quoted `${...}`. doubt: a `'` sits in a quoted `${...}` after a pattern
# operator. open: a quote or a bracket never closes. comments: {where each starts: where it ends}.
Scan = collections.namedtuple("Scan", "flag doubt open comments requote")
ZSH_ONLY = ("${(", "${${", "${$(")
# a bash pattern operator after the parameter of a `${`: #, %, /, ^ or ,
PATTERN_OPERATOR = re.compile(r"\$\{!?(?:[A-Za-z_]\w*|[0-9]+|[@*#?$!-])(?:\[[^\]]*\])?[#%/^,]")


def _scan(text, bash=False, heredoc=False, subs=None, ends=None):
    """Read a shell text to its end, as zsh or, with `bash`, as bash.

    Q-1 Only a backslash escape, '...' and $'...' and a comment in unquoted text, and the body of a quoted-delimiter
    heredoc are skipped. Everything inside double quotes, ${...}, $(...), backticks and other heredocs is scanned.
    Q-2 A ' directly inside a ${...} in double quotes is plain text to zsh. bash opens a quote there when the operator
    is a pattern one (#, %, /, ^, ,).
    Q-3 Such a ' is the one doubt: the text is then read whole as zsh and as bash, and a hit in either counts.
    Q-4 A reading that ends open is one its shell cannot run, and is dropped only when the other ends closed.

    With heredoc, text is an unquoted-delimiter body, where quotes and # are plain text. With a list as subs, adds to it
    the body of each $(...) and backtick that sits in double quotes or in such a heredoc. With a dict as ends, adds
    where each " that opens a string closes."""
    inside, pending = ["<<" if heredoc else ""], []  # what closes each context; the heredocs whose bodies come next
    starts = {}  # where the body of a substitution opened in quoted text starts, by its place in `inside`
    opened = {}  # where the " of a string starts, by its place in `inside`
    pattern = {}  # whether a quoted ${ has a pattern operator, by its place in `inside`
    flag, doubt, unended, comments, escaped, requote = None, False, False, {}, None, False
    i, n = 0, len(text)

    def close():
        inside.pop()
        if len(inside) in starts:
            subs.append(text[starts.pop(len(inside)):i])

    while i < n:
        c, top = text[i], inside[-1]
        if c == "\\":
            i += 2
            escaped = i if text[i - 1:i] != "\n" else None
            continue
        if flag is None and text.startswith(ZSH_ONLY, i):
            flag = text[i:_end(text, i + 1, "{", "}")]
        if text.startswith("$(", i):
            if subs is not None and top in QUOTES:
                starts[len(inside)] = i + 2
            inside.append(")")
            i += 2
            continue
        if c == "`":
            if top == "`":
                close()
            else:
                if subs is not None and top in QUOTES:
                    starts[len(inside)] = i + 1
                inside.append("`")
        elif top in QUOTES:
            if top != "<<" and text.startswith("${", i):
                pattern[len(inside)] = bool(PATTERN_OPERATOR.match(text, i))
                inside.append(QUOTED_BRACE)
                i += 2
                continue
            if top == QUOTED_BRACE:  # a " opens a string of its own; a ' or # is plain text, except in a pattern
                if c == '"':
                    requote = True
                    opened[len(inside)] = i
                    inside.append('"')
                elif c == "}":
                    inside.pop()
                elif c == "'" and pattern[len(inside) - 1]:
                    doubt = True
                    if bash:
                        k = text.find("'", i + 1)
                        unended = unended or k < 0
                        i = i if k < 0 else k
            elif c == top:
                inside.pop()
                if ends is not None and len(inside) in opened:
                    ends[opened.pop(len(inside))] = i
        elif c == '"':
            opened[len(inside)] = i
            inside.append('"')
        elif c == "'" or text.startswith("$'", i):
            k = i + (1 if c == "'" else 2)
            while k < n and text[k] != "'":
                k += 2 if c == "$" and text[k] == "\\" else 1
            unended = unended or k >= n
            i = k + 1
            continue
        elif text.startswith("${", i):
            inside.append("}")  # inside it, a # and a parenthesis are part of the pattern
            i += 2
            continue
        elif c == "}" and top == "}":
            inside.pop()
        elif c == "(" and top != "}":
            inside.append(")")
        elif c == ")" and top == ")":
            close()
        elif c == "#" and top != "}" and i != escaped and (i == 0 or text[i - 1] in " \t\n;&|()<>`") and not (
                text[i - 1:i] == "(" and GLOB_FLAG.match(text, i)):
            k = text.find("\n", i)
            comments[i] = n if k < 0 else k
            i = comments[i]
            continue
        elif text.startswith("<<<", i):
            i += 3
            continue
        elif text.startswith("<<", i) and top != "}":
            m = FLAG_HEREDOC.match(text, i)
            if m:
                pending.append(m)
                i = m.end()
                continue
        elif c == "\n" and pending:
            i += 1
            for m in pending:
                lines = text[i:].split("\n")
                end = next((k for k, x in enumerate(lines) if x.strip() == m.group(3)), None)
                if end is None:  # a << that is a shift has no terminator, and must not hide what follows
                    continue
                if not (m.group(1) or m.group(2)):
                    body = _scan("\n".join(lines[:end]), bash, True, subs)
                    flag, doubt, unended = flag or body.flag, doubt or body.doubt, unended or body.open
                    requote = requote or body.requote
                i += len("\n".join(lines[:end + 1])) + 1
            pending = []
            continue
        i += 1
    return Scan(flag, doubt, unended or len(inside) > 1, comments, requote)


def _readings(text):
    """The readings (_scan's `bash`) to take of a text: zsh alone, or, with a doubtful ', the one that ends closed when
    only one does, else both."""
    zsh = _scan(text)
    if not zsh.doubt:
        return [False]
    bash = _scan(text, True)
    if zsh.open != bash.open:
        return [zsh.open]
    return [False, True]


def zsh_flag(command):
    """The first zsh expansion flag or nested zsh expansion the command would expand, or None."""
    return next((flag for flag in (_scan(command, bash).flag for bash in _readings(command)) if flag), None)


def _shell_scripts(command, depth=0):
    """(shell, script) for each script the command gives to sh, bash, zsh, dash or ksh with -c, quotes removed, those inside them included."""
    for bash in _readings(command):
        texts = [_blank_heredocs(command), *_quoted_substitutions(command, bash)]
        for words in (w for text in texts for w in _commands(text, bash=bash)):
            i = _head(words)
            if i >= len(words) or os.path.basename(words[i].lstrip("\\")) not in SHELLS:
                continue
            for j, w in enumerate(words[i + 1:-1], i + 1):
                if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", w):
                    script = _shape(words[j + 1], keep=True)
                    yield os.path.basename(words[i].lstrip("\\")), script
                    if depth < 3:
                        yield from _shell_scripts(script, depth + 1)
                    break


def unchecked_script(command):
    """What in a `sh -c` script Claude Code stops the command for, or None: a nested zsh expansion, always; a zsh flag, or
    in a zsh script a quote inside a quoted `${...}`, only when the command names rm somewhere (#319, checked live on
    2.1.356: the same quotes in a bash script never prompted)."""
    names_rm = re.search(r"(?<![\w-])rm(?:dir)?\b", command)  # not `docker run --rm`
    for shell, script in _shell_scripts(command):
        flag = zsh_flag(script)
        if flag and (names_rm or not flag.startswith("${(")):
            return flag
        if names_rm and shell == "zsh" and any(_scan(script, bash).requote for bash in _readings(script)):
            return 'a quote inside "${...}"'
    return None


def _quoted_substitutions(command, bash=False):
    """The bodies of the command substitutions that sit in double quotes or in an unquoted-delimiter heredoc."""
    subs = []
    _scan(command, bash, subs=subs)
    return subs


OPENS = {"for", "while", "until", "if", "case", "select"}
CLOSES = {"done", "fi", "esac"}
BOUNDED = {"timeout", "xargs"}  # timeout ends the wait, xargs gives its command an empty stdin
REDIRECT = re.compile(r"&>>?|[<>]+[&|]?-?")


LEADS = {"{", "do", "then", "else", "elif", "if", "while", "until", "!", "time"}


def _simple(text):
    """(words, fed) for each simple command at the top level of a shell text, fed when a pipe or a `<` gives it its
    standard input. What sits in (...), $(...), backticks, { }, a loop, an if or a case is left out: such a block may
    be fed as a whole (`x | while read l`, `{ cat > f; } < g`), and this check only names what is sure to wait."""
    out, words, word, i, n = [], [], "", 0, len(text)
    depth, piped, fed = 0, False, False

    def flush_word():
        nonlocal word, depth
        first = all(w in LEADS for w in words)  # `do if`, `then for`: still where a command starts
        if word == "{" or (first and word in OPENS):
            depth += 1
        elif first and (word == "}" or word in CLOSES):
            depth = max(0, depth - 1)
        if word:
            words.append(word)
        word = ""

    def flush_cmd(pipe=False):
        nonlocal words, piped, fed
        flush_word()
        if words:
            if not depth and words[0] != "}" and words[0] not in CLOSES:
                out.append((words, piped or fed))
            words, piped, fed = [], pipe, False

    while i < n:
        c, two = text[i], text[i:i + 2]
        if c == "\\":
            word += "" if two == "\\\n" else two
            i += 2
        elif c == "'" or two == "$'":
            k = i + (1 if c == "'" else 2)
            while k < n and text[k] != "'":
                k += 2 if c == "$" and text[k] == "\\" else 1
            word += text[i:k + 1]
            i = k + 1
        elif c == '"':
            k = i + 1
            while k < n and text[k] != '"':
                k = _end(text, k + 1, "(", ")") if text[k:k + 2] == "$(" else k + (2 if text[k] == "\\" else 1)
            word += text[i:k + 1]
            i = k + 1
        elif c == "(" or two in ("$(", "<(", ">("):
            k = _end(text, i if c == "(" else i + 1, "(", ")")
            word += text[i:k]
            i = k
        elif c == "`":
            k = text.find("`", i + 1)
            k = n if k < 0 else k + 1
            word += text[i:k]
            i = k
        elif c == "#" and not word:
            k = text.find("\n", i)
            i = n if k < 0 else k
        elif c in " \t":
            flush_word()
            i += 1
        elif c in "<>" or two == "&>":
            m = REDIRECT.match(text, i)
            if word.isdigit():
                word = ""
            flush_word()
            fed = fed or "<" in m.group()
            words.append(m.group())
            i = m.end()
            while i < n and text[i] in " \t":
                i += 1
        elif c in ";&|\n)":
            flush_cmd(c == "|" and two != "||")
            i += 2 if two in ("||", "&&", "|&", ";;") else 1
        else:
            word += c
            i += 1
    flush_cmd()
    return out


def stdin_wait(command):
    """The first cat, tee or read that waits on a standard input nothing feeds, or None."""
    for words, fed in _simple(_blank_heredocs(command)):
        i = _head(words)
        if fed and words[0] == "exec":  # `exec < f` feeds every command after it
            return None
        if i >= len(words) or fed or BOUNDED & set(words[:i]):
            continue
        name, args, k = os.path.basename(words[i].lstrip("\\")), [], i + 1
        while k < len(words):
            if REDIRECT.fullmatch(words[k]):
                k += 2
                continue
            args.append(words[k])
            k += 1
        if "--help" in args or "--version" in args:
            continue
        if name == "tee" or (name == "cat" and all(a.startswith("-") for a in args)) or (
                name == "read" and not any(re.match(r"-[A-Za-z]*[tu]", a) for a in args)):
            return " ".join(words[i:])
    return None


DECLARE = {"export", "local", "typeset", "declare", "readonly"}
RUNS_VAR = re.compile(r'"?\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))"?')
TEMPO_SCRIPT = re.compile(r"tempo_[a-z_]+\.py")
NAME = re.compile(r"[A-Za-z_]\w*")


def _end(text, i, opener, closer):
    """The index just past the closer that matches the opener at text[i] (nesting counted)."""
    depth = 0
    while i < len(text):
        if text[i] == opener:
            depth += 1
        elif text[i] == closer:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


def _shape(raw, keep=False):
    """An assignment's value as the shell stores it, quotes removed and every expansion ($(...), `...`, ${...},
    $NAME) replaced by one NUL: a space inside an expansion is not a space in the value. With keep, the expansions
    stay as written: the value to show in a message."""
    out, i, n, quote = [], 0, len(raw), None
    while i < n:
        c = raw[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                out.append(c)
        elif quote == "$'":
            if c == "\\" and i + 1 < n:
                out.append(raw[i + 1])
                i += 1
            elif c == "'":
                quote = None
            else:
                out.append(c)
        elif c == "\\" and i + 1 < n:
            out.append(raw[i + 1])
            i += 1
        elif c == '"':
            quote = None if quote == '"' else '"'
        elif c == "'" and quote is None:
            quote = "'"
        elif c == "$" and raw[i + 1:i + 2] == "'" and quote is None:
            quote = "$'"
            i += 1
        elif c == "$" and raw[i + 1:i + 2] == "(":
            k = _end(raw, i + 1, "(", ")")
            out.append(raw[i:k] if keep else "\0")
            i = k
            continue
        elif c == "$" and raw[i + 1:i + 2] == "{":
            k = _end(raw, i + 1, "{", "}")
            out.append(raw[i:k] if keep else "\0")
            i = k
            continue
        elif c == "$" and i + 1 < n and (raw[i + 1].isalnum() or raw[i + 1] in "_@*#?$!-"):
            m = NAME.match(raw, i + 1)
            k = m.end() if m else i + 2
            out.append(raw[i:k] if keep else "\0")
            i = k
            continue
        elif c == "`":
            k = raw.find("`", i + 1)
            k = n if k < 0 else k + 1
            out.append(raw[i:k] if keep else "\0")
            i = k
            continue
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _several_words(value):
    """True when the value reads as a command line (`uv run x.py`, `git -C /tmp`, `uv `), not as one path that holds a
    space (`$HOME/Library/Application Support/x`, `/Applications/My App/x`)."""
    if not re.search(r"\s", value):
        return False
    if TEMPO_SCRIPT.search(value):
        return True
    if "\0" not in value and os.path.exists(value):
        return False
    words = value.split()
    return "/" not in words[0] or any(w.startswith(("-", "/")) for w in words[1:])


def var_command(command):
    """(name, value, rest) when a simple command runs a variable this command set to several words, else None.

    `C="uv run x.py"; $C check` works in bash but not in zsh, which does not split a variable into words (#176).
    Only a variable set in this same command counts (shell state does not outlive a Bash call), and only where it is
    the command run: `echo $C`, `${=C}` and `eval "$C ..."` pass, and so do the patterns of a case block (its
    branch bodies are checked). A value
    counts as several words only by a space outside its expansions, and only when it does not read as one path
    (a first word without a slash, or a later word that starts with - or /); a value that names a TEMPO script
    always counts. `for NAME in`, `read NAME` and a bare `local`, `typeset` or `declare NAME` set the variable again,
    so the earlier value no longer counts."""
    for bash in _readings(command):
        closed = set()
        hit = _var_reading(_commands(_blank_heredocs(command), closed, bash=bash), closed)
        if hit:
            return hit
    return None


def _var_reading(cmds, closed):
    seen, in_case = {}, False
    for k, words in enumerate(cmds):
        if words[0] in DECLARE:
            rest = [w for w in words[1:] if not w.startswith("-")]
            if not all(ASSIGN.match(w) for w in rest):
                if words[0] in ("local", "typeset", "declare"):  # export C and readonly C keep C's value
                    for w in rest:
                        seen.pop(w.split("=", 1)[0].rstrip("+"), None)
                continue
            assigns = rest
        else:
            assigns = words
        if all(ASSIGN.match(w) for w in assigns):
            for w in assigns:
                name, raw = w.split("=", 1)
                seen[name.split("[", 1)[0].rstrip("+")] = (_shape(raw), raw)
            continue
        i = _head(words)
        if i >= len(words):
            continue
        head = words[i]
        if head == "case":
            in_case = True
        elif head == "esac":
            in_case = False
        elif head == "for" and i + 1 < len(words):
            seen.pop(words[i + 1], None)
        elif head == "read":
            for w in words[i + 1:]:
                if NAME.fullmatch(w):
                    seen.pop(w, None)
        if in_case and k in closed:  # `  $X) ...;;` is a pattern, not a command; the branch body after it is
            continue
        m = RUNS_VAR.fullmatch(head)
        name = m and (m.group(1) or m.group(2))
        if name in seen and _several_words(seen[name][0]):
            return name, _shape(seen[name][1], keep=True), " ".join(words[i + 1:])
    return None


def _var_reason(hit):
    name, value, rest = hit
    return (f"TEMPO guard: `${name}` runs the shell variable {name}, which holds several words ({value}). zsh does not "
            f"split a variable into words, so it looks for one program named \"{value}\" and fails. Write the command "
            f"out in full in each call instead: {' '.join(value.split() + rest.split())}. Do not ask the user.")


def _deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def _crashed(broke, part, error):
    """Record for guard_bash.py that the check, or the part `part` of it, crashed. The command goes through all the
    same."""
    if broke is not None:
        broke.append((f"spawn guard's {part}" if part else "spawn guard", error))


def _open_tasks(raw, broke, limit):
    """(the folders of this session's open tasks, what to say when the store cannot be read, else None)."""
    try:
        sys.path.insert(0, SCRIPTS)
        import tempo_state
    except Exception as e:
        _crashed(broke, "", e)
        return [], None
    try:
        import tempo_procs
        owner = tempo_procs.find_owner()
        if not owner:
            return [], None
        with tempo_state.short_waits():
            mine = tempo_state.hook_dirs(owner, raw, limit) or []
            return [d for d in mine
                    if tempo_procs.task_status(d, stored=True)[0] not in tempo_procs.ENDED | {"GONE"}], None
    except tempo_state.StoreError as e:
        return [], tempo_state.hook_off(e)
    except Exception as e:
        _crashed(broke, "", e)
        return [], None


def _task_arg(open_tasks):
    return open_tasks[-1] if len(open_tasks) == 1 else "<task folder: " + " | ".join(open_tasks) + ">"


def _powershell_start(command, bg):
    """How a command of the PowerShell tool starts a process that outlives it, or None. A TEMPO script that starts or runs
    things, and TEMPO_ALLOW_DETACH=1 (`$env:TEMPO_ALLOW_DETACH=1;` or a comment), let it through as in Bash."""
    sys.path.insert(0, HERE)
    import read_powershell
    found = read_powershell.Reading(command)
    starts = found.starts + ["a detached start in a shell -c"] * any(map(detaches, found.scripts))
    if not (starts or bg) or re.search(r"tempo_procs\.py|tempo_run\.py|TEMPO_ALLOW_DETACH\s*=\s*['\"]?1", command):
        return None
    if starts:
        return " and ".join(dict.fromkeys(starts))
    words = found.alone()
    return None if words and only_a_watch(shlex.join(words)) else "run_in_background"


def _powershell(command, bg, raw, broke, limit):
    """check() for a command of the PowerShell tool."""
    try:
        how = _powershell_start(command, bg)
    except Exception as e:
        _crashed(broke, "", e)
        return None
    if not how:
        return None
    open_tasks, off = _open_tasks(raw, broke, limit)
    if not open_tasks:
        return off
    procs, task = f"{SCRIPTS}/tempo_procs.py", _task_arg(open_tasks)
    return _deny(
        f"TEMPO guard: this session runs a TEMPO task, and a process started with {how} can outlive the agent and the "
        "session (leftover emulators and servers filled a machine's memory). For a command that ends, run it directly, or "
        "with `Start-Process -Wait`; for a test or build use the run script <run>. For a server, emulator, watcher or "
        f"container that must keep running: python3 {procs} start --task {task} --label <short name> "
        "[--ready '<log line regex>'] -- '<command, in bash syntax>'  and stop it when done with: "
        f"python3 {procs} stop --task {task} --label <short name>. A TEMPO watcher (such as `tempo_ci.py watch`) passes with "
        "run_in_background when it is the whole command. Only if Jorge asked for this process outside the task, put "
        "`$env:TEMPO_ALLOW_DETACH=1;` in front of the command. Do not ask the user.")


def check(raw, broke=None, limit=None):
    """What the guard says of the hook's input `raw`: the object to print, or None. `broke`: a list that gets each part
    that crashed. `limit`: the seconds a run again on a fixed Python gets. tempo_state.Reran goes through: that run
    printed the answer."""
    try:
        data = json.loads(raw)
        ti = data.get("tool_input") or {}
        command = ti.get("command") or ""
        bg = bool(ti.get("run_in_background"))
        powershell = data.get("tool_name") == "PowerShell"
    except Exception:
        return None
    if powershell:
        return _powershell(command, bg, raw, broke, limit)
    try:  # fails open on its own: an error here must not switch off the guards below
        var = var_command(command)
    except Exception as e:
        _crashed(broke, "shell-variable check", e)
        var = None
    if var and TEMPO_SCRIPT.search(var[1]):  # a TEMPO script: denied in every session, as <cfg> runs before any task registers
        return _deny(_var_reason(var))
    try:
        kills = bool(KILLS.search(QUOTED.sub("''", command))) and "TEMPO_ALLOW_KILL=1" not in command
        rm = None if "TEMPO_ALLOW_RM=1" in command else unguarded_rm(command)
        try:
            cdglob = None if "TEMPO_ALLOW_RM=1" in command else cd_rm_glob(command)
        except Exception as e:
            _crashed(broke, "rm-after-cd check", e)
            cdglob = None
        try:
            flag = zsh_flag(command)
        except Exception as e:
            _crashed(broke, "zsh-expansion check", e)
            flag = None
        try:
            script = None if "TEMPO_ALLOW_RM=1" in command else unchecked_script(command)
        except Exception as e:
            _crashed(broke, "shell-script check", e)
            script = None
        try:
            waits = stdin_wait(command)
        except Exception as e:
            _crashed(broke, "standard-input check", e)
            waits = None
        chained = bool(WAIT_THEN.search(command))
        if not kills and not rm and not cdglob and not var and not waits and not flag and not script and not chained:
            if not (bg or detaches(command)):
                return None
            if re.search(r"tempo_procs\.py|tempo_run\.py|TEMPO_ALLOW_DETACH=1", command):
                return None
            # The stall watcher (orchestrator 2.7.0), the CI watcher (3.12.1), the end-of-run `settle` (3.12.3) and the
            # fleet and campaign watchers (`tempo_fleet.py` or `tempo_campaign.py status --wait`/`--watch`) run as
            # background Bash commands; only when one is the whole command. Their supervisors are spawned by the
            # scripts, not by a Bash command.
            if bg and not detaches(command) and only_a_watch(command):
                return None
    except Exception as e:
        _crashed(broke, "", e)
        return None
    open_tasks, off = _open_tasks(raw, broke, limit)
    if not open_tasks:
        return off
    procs = f"{SCRIPTS}/tempo_procs.py"
    task = _task_arg(open_tasks)
    if cdglob:
        return _deny(f"TEMPO guard: `{cdglob}` removes a glob after a cd. Claude Code cannot follow the cd, so it stops "
                     "`cd ... && rm -rf <glob>` with a \"Dangerous rm operation\" permission prompt even under bypassPermissions, "
                     "and the task waits until Jorge answers. Work in a fresh folder instead: run `mktemp -d` in a call "
                     "of its own, use the path it prints, and remove it in a later call by that literal absolute path, or leave it (a browser profile is deleted, not left). Only if Jorge asked for this exact rm, "
                     "put TEMPO_ALLOW_RM=1 in the command. Do not ask the user.")
    if rm:
        return _deny(f"TEMPO guard: `{rm}` deletes through a shell variable, and Claude Code stops such an rm with a permission "
                     "prompt that blocks the task until Jorge answers. `${NAME:?}` does not help for a variable set in the same "
                     "command. Write the literal absolute path instead: create the folder in one Bash call (`mktemp -d` alone "
                     "prints the path), remove it in a later call by that literal absolute path, or leave it (a browser profile is deleted, not left). Only if Jorge "
                     "asked for this exact rm, put TEMPO_ALLOW_RM=1 in the command. Do not ask the user.")
    if flag:
        return _deny(f"TEMPO guard: `{flag[:80]}` uses a zsh expansion flag or a nested expansion. Claude Code cannot read one and stops the command "
                     "with a permission prompt that blocks the task until Jorge answers. Split lines with "
                     "`while IFS= read -r x; do ...; done` (fed by a pipe or a file), join or change case with `paste` or `tr`, "
                     "and pass lines as arguments with `| xargs <command>`. Replace a nested expansion with two steps "
                     "(`E=${D%/}`, then `$E`). Do not ask the user.")
    if script:
        return _deny(f"TEMPO guard: the script of a shell -c holds {script[:80]}, which Claude Code cannot check, so it stops the "
                     "command with a permission prompt that blocks the task until Jorge answers, even when nothing is removed. "
                     "Write the script to a file (the Write tool, or a heredoc with a quoted delimiter) and run that file: "
                     "`zsh -f <file>`, `bash <file>` or `python3 <file>`. Do not ask the user.")
    if var:
        return _deny(_var_reason(var))
    if waits:
        return _deny(f"TEMPO guard: `{waits}` waits on standard input and nothing feeds it, so the command would hang until its "
                     "timeout and stay behind as a background shell after the task ends. Feed it (a heredoc, a pipe or < file), "
                     "write an empty file with `: > file`, or drop it if it is a leftover. Do not ask the user.")
    if chained:
        return _deny("TEMPO guard: `tempo_run.py wait <ID>` exits 0 while the run still goes on, so what follows `&&` would start "
                     "without a result. Run the wait alone, again while it prints RUNNING, and read the EXIT in its RUN line; "
                     "then run the next command in a call of its own. Do not ask the user.")
    if kills:
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "TEMPO guard: pkill and killall stop processes by name anywhere on this machine, and other TEMPO "
                "tasks share it (a pkill of flutter_tester in one task was followed by three other tasks' commands dying). "
                f"To cancel a test or build run you started: python3 {SCRIPTS}/tempo_run.py stop <ID> "
                "(the ID its RUNNING line printed). To stop a service you started: "
                f"python3 {procs} stop --task {task} --label <short name>. To stop one process you started yourself, "
                "kill its PID. Only if Jorge asked for this kill by name, put TEMPO_ALLOW_KILL=1 in the command. "
                "Do not ask the user."
            ),
        }}
    watcher = WATCHER.search(command)
    if watcher:
        short = (f"python3 {SCRIPTS}/tempo_ci.py watch --task {task}" if watcher.group(1)
                 else "python3 <the script's path> with its arguments")
        return _deny("TEMPO guard: a TEMPO watcher passes only when it is the whole command: no variable, pipe, redirect or "
                     "second command, and with the Bash tool's run_in_background. Run exactly this, paths written out: "
                     f"`{short}`" + (" (with several open PRs, add `--pr <url>`; it finds every file and setting itself)"
                                      if watcher.group(1) else "") + ". Do not ask the user.")
    how = "run_in_background" if bg else "nohup, setsid, disown or a trailing &"
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": (
            f"TEMPO guard: this session runs a TEMPO task, and a process started with {how} outlives "
            "the agent and the session (leftover emulators and servers filled the Mac's memory). "
            "For a server, emulator, simulator, watcher or container that must keep running, start it with: "
            f"python3 {procs} start --task {task} --label <short name> [--ready '<log line regex>'] "
            "[--stop '<command that stops it, e.g. docker compose -p <project> down>'] -- '<command>'  "
            f"and stop it when done with: python3 {procs} stop --task {task} --label <short name>. "
            "For a test, build or other command that ends, use the run script <run> instead. "
            "Only if Jorge asked for this process outside the task, put TEMPO_ALLOW_DETACH=1 in the command. "
            "Do not ask the user."
        ),
    }}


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
