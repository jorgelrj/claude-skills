"""Reads a command of the PowerShell tool for the two checks of guard_bash.py. Not a hook itself.

`Reading(command)` gives:
- `shell`: the pushes and `gh stack` commands of the command as POSIX shell lines, with the `cd`s and GIT_DIR changes
  before them, which guard_push.py then reads as it reads a Bash command. A word that PowerShell would fill in at run
  time keeps its `$`, so the push check says that it cannot read it.
- `starts`: each start of a process that outlives the command, as words for the refusal.
- `scripts`: the scripts given to `bash -c` and the like, which guard_spawn.py reads as Bash.

It reads quotes ('', "", here-strings), backtick escapes, comments, variables that hold a plain string, list or table,
`&` and `.` before a command, script blocks, `$(...)`, `iex`, `Start-Process`, and the commands inside
`powershell -Command`, `-EncodedCommand`, `cmd /c` and `bash -c`. It runs nothing and looks nothing up. It is a guard
against mistakes, not a sandbox: a script file, an alias the command defines itself, a string built at run time and
.NET calls other than [Diagnostics.Process]::Start are not read.
"""
import base64
import re
import shlex

QUOTES = {**dict.fromkeys("'\u2018\u2019\u201a\u201b", "'"), **dict.fromkeys('"\u201c\u201d\u201e', '"')}
# `e is an escape character only in PowerShell 7; 5.1 reads it as an e, and so does this
ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
PLAIN = re.compile(r"[\w./\\:=+~^%!*?\[\]-]+")  # characters with no meaning of their own inside a word
MAX_NEST = 60  # brackets inside brackets; deeper ones are read as plain characters
MAX_DEPTH = 5  # commands inside the string of another command
UNKNOWN = "$_"  # a value only PowerShell knows
SINGLE = re.compile("(?:[^\u2018\u2019\u201a\u201b']|[\u2018\u2019\u201a\u201b']{2})*")
DOUBLED = re.compile("([\u2018\u2019\u201a\u201b'])[\u2018\u2019\u201a\u201b']")
VARIABLE = re.compile(r"[$@](?:\{([^}]*)\}|([\w:]+))")
# $x = ..., [string]$x += ..., $x.key = ..., $x['key'] = ...; any other target is found by the `=` behind it
ASSIGN = re.compile(r"(?:\[[\w.\[\], ]+\]\s*)?\$(?:\{([^}\n]*)\}|([\w:.]+))(?:\[\s*['\"]([\w-]+)['\"]\s*\])?"
                    r"\s*([-+*/%]|\?\?)?=(?!=)")
# keywords whose block ends the statement, so that a command may follow it on the same line
BLOCKS = {"if", "elseif", "else", "foreach", "for", "while", "do", "switch", "try", "catch", "finally", "trap",
          "function", "filter", "begin", "process", "end", "param", "until"}
LEADS = {"return", "exit", "throw", "else", "do"}  # keywords with a command right behind them
# programs that run the one they are given: those of guard_push.py, and winpty
WRAPPERS = {"env", "sudo", "timeout", "nice", "time", "xargs", "nohup", "command", "builtin", "exec", "setsid", "winpty"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
JOBS = {"start-job", "sajb", "start-threadjob"}
PROCESS_START = re.compile(r"(?:\[[\w.]+\])*\[(?:system\.)?diagnostics\.process\]::start\b", re.I)
START_VALUES = ("filepath", "path", "pspath", "argumentlist", "args", "credential", "workingdirectory",
                "redirectstandarderror", "redirectstandardinput", "redirectstandardoutput", "verb", "windowstyle",
                "environment")
START_SWITCHES = ("wait", "passthru", "nonewwindow", "loaduserprofile", "usenewenvironment", "whatif", "confirm")
POWERSHELL_VALUES = ("executionpolicy", "ep", "windowstyle", "version", "inputformat", "outputformat", "of",
                     "configurationname", "configurationfile", "custompipename", "settingsfile", "psconsolefile")


class Word:
    """One word: its text without quotes and escapes; `quoted` when it starts in a quote; `joined` when a comma stands
    before it; `sub`, the commands inside its brackets; `block`, the ones of a script block or a table; `array` for
    `@(...)`, `table` for `@{...}`."""
    def __init__(self, text="", quoted=False):
        self.text, self.quoted, self.joined, self.sub, self.block = text, quoted, False, None, None
        self.array = self.table = False


class Command:
    """`assigns`: the (variable, operator) pairs it is assigned to; `target`: it is no command, but what stands before an
    `=` that ASSIGN does not read (`$a, $b`, the key of a table) or before the `in` of a foreach.
    `params`: a param(...) block."""
    def __init__(self, piped=False):
        self.words, self.call, self.background, self.redirected = [], False, False, False
        self.piped, self.assigns, self.target, self.params = piped, [], False, False

    @property
    def expression(self):
        """The first word is a value, not the name of a command (`'git push'`, `$x`, `(...)`)."""
        first = self.words[0]
        return self.target or not self.call and (first.quoted or first.text[:1] in ("$", "[", "@"))


def parse(text):
    """The commands of a PowerShell text."""
    return _commands(text, 0, "", 0)[0]


def _commands(s, i, closer, nest, table=False):
    """The commands from s[i] up to the bracket `closer`, and the place after it. `table`: they are `key = value` pairs."""
    out, cmd, word, n = [], Command(), None, len(s)
    joined = skip = False  # a comma came before the next word; the next word is the target of a redirection
    key = table  # what comes next is the key of a table

    def end_word():
        nonlocal cmd, word, joined, skip
        if word is not None:
            if skip:
                skip = False
            else:
                word.joined, joined = joined and bool(cmd.words), False
                cmd.words.append(word)
                if cmd.call or cmd.assigns or key or word.quoted:
                    pass
                elif len(cmd.words) == 1 and word.text.lower() in LEADS:
                    end_lead()
                elif len(cmd.words) == 2 and word.text.lower() == "in" and cmd.words[0].text[:1] == "$":
                    cmd.target = True  # foreach ($x in ...)
                    end_lead()
        word = None

    def end_lead():
        nonlocal cmd
        out.append(cmd)
        cmd = Command()

    def end_command(piped=False):
        nonlocal cmd, joined, skip
        end_word()
        if cmd.words or cmd.assigns:
            out.append(cmd)
            cmd = Command(piped)
        else:
            cmd.piped = cmd.piped or piped
        joined = skip = False

    while i < n:
        c, kind = s[i], QUOTES.get(s[i])
        fresh = word is None
        start = fresh and not cmd.words
        if closer and c == closer:
            end_command()
            return out, i + 1
        if c == "`":
            rest = re.compile(r"\r?\n").match(s, i + 1)
            if rest:  # a line continuation
                end_word()
                i = rest.end()
                continue
            word = word or Word()
            word.text += ESCAPES.get(s[i + 1:i + 2], s[i + 1:i + 2])
            i += 2
        elif c in " \t\r\f\v\u00a0":
            end_word()
            i += 1
        elif c in ";\n":
            end_command()
            key = table
            i += 1
        elif c == "|":
            end_command(piped=s[i + 1:i + 2] != "|")
            i += 1 if s[i + 1:i + 2] != "|" else 2
        elif c == "&":
            if s[i + 1:i + 2] == "&":
                end_command()
                i += 2
            else:
                end_word()
                if cmd.words:
                    cmd.background = True
                    end_command()
                else:
                    cmd.call = True
                i += 1
        elif c == "." and start and (s[i + 1:i + 2] in " \t{\"'$" and s[i + 1:i + 2]):  # dot-sourcing
            cmd.call = True
            i += 1
        elif c == "#" and fresh:
            i = s.find("\n", i)
            i = n if i < 0 else i
        elif s.startswith("<#", i) and fresh:
            i = s.find("#>", i)
            i = n if i < 0 else i + 2
        elif c == ">":
            if word is not None and not word.quoted and re.fullmatch(r"\d|\*", word.text):
                word = None  # the stream: 2>, *>
            end_word()
            m = re.compile(r">>?(&\d)?").match(s, i)
            if not m[1]:
                cmd.redirected = skip = True
            i = m.end()
        elif c == ",":
            end_word()
            joined = True
            i += 1
        elif c == "@" and fresh and s[i + 1:i + 2] in QUOTES and (m := re.compile(r"@.[ \t]*\r?\n").match(s, i)):
            quote, word = QUOTES[s[i + 1]], Word()
            word.quoted = True
            close = re.compile("\n[" + "".join(q for q, k in QUOTES.items() if k == quote) + "]@").search(s, m.end() - 1)
            stop = close.start() if close else n
            body = s[m.end():stop].removesuffix("\r")
            if quote == '"':
                body, word.sub = _expand(body, nest)
            word.text = body
            i = close.end() if close else n
        elif kind == "'":
            word = word or Word()
            word.quoted = word.quoted or fresh
            m = SINGLE.match(s, i + 1)
            word.text += DOUBLED.sub(r"\1", m[0])
            i = m.end() + 1
        elif kind == '"':
            word = word or Word()
            word.quoted = word.quoted or fresh
            value, sub, i = _double(s, i + 1, nest)
            word.text += value
            word.sub = (word.sub or []) + sub or word.sub
        elif start and not cmd.call and not key and c in "[$" and (m := ASSIGN.match(s, i)):
            cmd.assigns.append(((m[1] or m[2]).lower() + ("." + m[3].lower() if m[3] else ""), m[4] or ""))
            i = m.end()
        elif c == "$" and s[i + 1:i + 2] == "{":
            word = word or Word()
            close = s.find("}", i)
            close = n if close < 0 else close
            word.text += "$" + s[i + 2:close]
            i = close + 1
        elif nest < MAX_NEST and (c == "(" or c in "$@" and s[i + 1:i + 2] == "("):
            head = word or (cmd.words[-1] if cmd.words else Word())
            params = c == "(" and not cmd.call and not head.quoted and re.fullmatch(r"(\[.*\])?param", head.text, re.I) \
                and (len(cmd.words) < 2 or cmd.words[0].text[:1] == "[")
            word = word or Word()
            word.array = fresh and c == "@"
            sub, i = _commands(s, i + (1 if c == "(" else 2), ")", nest + 1)
            word.sub = (word.sub or []) + sub
            word.text += UNKNOWN
            if params:
                end_word()
                cmd.params = True
                end_command()  # a command may follow on the same line
        elif nest < MAX_NEST and (c == "{" or c == "@" and s[i + 1:i + 2] == "{"):
            word = word or Word()
            word.table = c == "@"
            sub, i = _commands(s, i + (1 if c == "{" else 2), "}", nest + 1, c == "@")
            word.block = (word.block or []) + sub
            word.text += UNKNOWN
            if c == "{" and cmd.words and not cmd.words[0].quoted and cmd.words[0].text.lower() in BLOCKS:
                end_command()
            elif c == "{" and not cmd.words and not cmd.call and not cmd.assigns:
                end_command()  # a bare block, as after `else` on a line of its own
        elif c in ")}":
            end_command()
            i += 1
        else:
            word = word or Word()
            m = PLAIN.match(s, i)
            first = cmd.words[0] if cmd.words else word
            if m and "=" in m[0] and (key or not cmd.call and not first.quoted
                                      and (first.text or m[0])[:1] in ("$", "[")):
                left, _, _ = m[0].partition("=")  # an assignment: a new command starts behind the `=`
                i += len(left) + 1
                word.text = re.sub(r"([-+*/%]|\?\?)$", "", word.text + left)
                if not word.text and not word.quoted:
                    word = None
                cmd.target = True
                end_command()
                cmd.target = key = False
                continue
            word.text += m[0] if m else c
            i = m.end() if m else i + 1
            if fresh and word.text == "--%":
                word = None  # the rest of the line goes to the program as it stands
                stop = re.compile(r"[|\n]").search(s, i)
                stop = stop.start() if stop else n
                for text in _split(s[i:stop]):
                    word = Word()
                    word.text = text
                    end_word()
                i = stop
            elif not cmd.words and word.text.lower() in BLOCKS and s[i:i + 1] in ("{", "("):
                end_word()  # `else{`, `if(`
    end_command()
    return out, i


def _double(s, i, nest, closing=True):
    """The text of a double-quoted string from s[i], the commands in its `$(...)`, and the place after it."""
    text, sub, n = [], [], len(s)
    while i < n:
        c = s[i]
        if c == "`" and i + 1 < n:
            text.append(ESCAPES.get(s[i + 1], s[i + 1]))
            i += 2
        elif closing and QUOTES.get(c) == '"':
            if QUOTES.get(s[i + 1:i + 2]) != '"':
                return "".join(text), sub, i + 1
            text.append(c)
            i += 2
        elif c == "$" and s[i + 1:i + 2] == "(" and nest < MAX_NEST:
            more, i = _commands(s, i + 2, ")", nest + 1)
            sub += more
            text.append(UNKNOWN)
        else:
            text.append(c)
            i += 1
    return "".join(text), sub, i


def _expand(body, nest):
    text, sub, _ = _double(body, 0, nest, closing=False)
    return text, sub


def _split(line):
    """A Windows command line as words: spaces part them outside double quotes."""
    return [w[0].replace('"', "") for w in re.finditer(r'(?:[^\s"]|"[^"]*"?)+', line)]


def stem(program):
    """git for `C:\\Program Files\\Git\\cmd\\git.exe`, start-process for `Microsoft...Management\\Start-Process`."""
    return re.sub(r"\.(exe|cmd|bat|com)$", "", re.split(r"[\\/]", program.strip())[-1].lower())


class Reading:
    def __init__(self, command):
        self.starts, self.scripts, self._lines = [], [], []
        self._vars, self._depth, self._pushed = {}, 0, 0
        self.commands = parse(command)
        self._all(self.commands)
        self.shell = "\n".join(self._lines)

    def alone(self):
        """The words of the command when it is one program call and nothing else that runs, a `cd` before it aside; else
        None."""
        cmds = self.commands
        if len(cmds) == 2 and cmds[0].words and self._name(cmds[0]) in ("cd", "set-location", "sl", "chdir"):
            cmds = cmds[1:]
        if len(cmds) != 1 or not cmds[0].words:
            return None
        cmd = cmds[0]
        plain = not (cmd.expression or cmd.background or cmd.redirected or cmd.assigns
                     or any(w.sub or w.block or "$" in w.text for c in self.commands for w in c.words))
        return [w.text for w in cmd.words] if plain else None

    # what a word holds

    def _values(self, word):
        """The strings a word stands for: itself, a variable's or a list's strings. One with a `$` is not known."""
        if word.sub is not None and word.text == UNKNOWN and not word.quoted:
            found = self._literal(word.sub)
            return [word.text] if found is None else found
        m = VARIABLE.fullmatch(word.text)
        if m:
            held = self._vars.get((m[1] or m[2]).lower())
            return [held] if isinstance(held, str) else held if isinstance(held, list) else ["$" + (m[1] or m[2])]
        return [word.text]

    def _literal(self, cmds):
        """The strings of commands that are only strings, variables and lists of them, else None. One with a `$` is not
        known."""
        out = []
        for cmd in cmds:
            for k, w in enumerate(cmd.words):
                if cmd.assigns or cmd.call or cmd.target or k and not w.joined or w.block is not None:
                    return None
                if w.quoted:
                    out.append(w.text)
                elif w.text[:1] == "$" and (w.sub is None or w.text == UNKNOWN):
                    out += self._values(w)
                else:
                    return None
        return out

    def _held(self, cmd):
        """What a variable holds after `= cmd`: a string, a list of strings, a table (a dict of lists), or None when it is
        not known."""
        if len(cmd.words) == 1 and not cmd.call:
            w = cmd.words[0]
            if w.table and w.text.lower() in (UNKNOWN, "[ordered]" + UNKNOWN, "[hashtable]" + UNKNOWN):
                return self._table(w.block)
            m = VARIABLE.fullmatch(w.text)
            if m and not w.quoted and w.sub is None and w.block is None:
                return self._vars.get((m[1] or m[2]).lower(), w.text)
            if w.sub and len(w.sub) == 1 and re.fullmatch(r"\$_(\.(source|path|definition))?", w.text, re.I):
                path = _path(w.sub[0])
                if path:
                    return path
        found = _path(cmd) or self._literal([_unassigned(cmd)])
        return found[0] if isinstance(found, list) and len(found) == 1 and not cmd.words[0].array else found

    def _table(self, cmds):
        out = {}
        for k, cmd in enumerate(cmds):
            if cmd.target and cmd.words:
                value = cmds[k + 1:k + 2]
                known = value and value[0].words and not value[0].target and not any(c.piped for c in cmds[k + 2:k + 3])
                out[(self._texts(cmd.words[:1]) or [""])[0].lower()] = _listed(self._held(value[0]) if known else None)
        return out

    def _name(self, cmd):
        """The program or cmdlet a command runs, "" for an expression."""
        if not cmd.words or cmd.expression:
            return ""
        first = cmd.words[0]
        if first.sub and len(first.sub) == 1 and not first.quoted:  # & (Get-Command git) ..., & (gcm git).Source ...
            path = _path(first.sub[0])
            if path:
                return stem(path)
        return stem((self._values(first) or [""])[0])

    def _params(self, words, values, switches=()):
        """(the parameters by full name: their words, the other words) of a cmdlet call. PowerShell takes any start of
        a name that fits one parameter."""
        named, rest, k = {}, [], 0
        while k < len(words):
            w = words[k]
            k += 1
            splat = None if w.quoted or w.text[:1] != "@" else self._vars.get(w.text[1:].lower())
            if isinstance(splat, dict):
                for name, texts in splat.items():
                    hits = [name] if name in values + switches else [x for x in values + switches if x.startswith(name)]
                    named.update({x: [Word(t, True) for t in texts] for x in hits[:1]})
                continue
            m = None if w.quoted else re.match(r"[-\u2013\u2014](\w+)(:?)(.*)", w.text, re.S)
            if not m:
                rest.append(w)
                continue
            name = m[1].lower()
            hits = [name] if name in values + switches else [x for x in values + switches if x.startswith(name)]
            got = []
            if m[2] and m[3]:
                w.text = m[3]
                got.append(w)
            elif (m[2] or hits and hits[0] in values) and k < len(words):
                got.append(words[k])
                k += 1
            while got and k < len(words) and words[k].joined:
                got.append(words[k])
                k += 1
            if hits:
                named[hits[0]] = got
        return named, rest

    def _texts(self, words):
        return [v for w in words for v in self._values(w)]

    # what the commands do

    def _line(self, *words):
        self._lines.append(" ".join(map(shlex.quote, words)))

    def _group(self, run, *args):
        """run(*args) with its own folder and GIT_DIR: another process, or a job."""
        if self._depth >= MAX_DEPTH:
            return
        saved, self._pushed, self._depth = self._pushed, 0, self._depth + 1
        self._lines.append("(")
        run(*args)
        self._lines += [")"] * (self._pushed + 1)
        self._pushed, self._depth = saved, self._depth - 1

    def _text(self, text):
        self._all(parse(text))

    def _all(self, cmds):
        before = None
        for cmd in cmds:
            self._command(cmd, before)
            before = cmd

    def _command(self, cmd, before):
        words, name = cmd.words, self._name(cmd)
        for w in words:
            if w.sub:
                self._all(w.sub)
                if cmd.params or name in ("function", "filter"):  # a default value is not what the caller gives
                    for var, _ in (a for c in w.sub for a in c.assigns):
                        self._vars.pop(var, None)
            if w.block:
                (self._group if name in JOBS else lambda run, a: run(a))(self._all, w.block)
        if cmd.target:  # these variables get a value that is not followed
            for w in words:
                m = re.match(r"(?:\[.*\])?\$([\w:]+)", w.text)
                if m and not w.quoted:
                    self._vars.pop(m[1].lower(), None)
            return
        if cmd.background:
            self.starts.append("a trailing &")
        if cmd.assigns:
            self._assign(cmd)
        if not words:
            return
        if cmd.expression:
            for w in words:
                if w.quoted or not PROCESS_START.match(w.text):
                    continue
                self.starts.append("[Diagnostics.Process]::Start")
                given = self._literal(w.sub or []) or [""]
                self._program([given[0]] + _split(" ".join(given[1:])))
            return
        args = words[1:]
        if any(not w.quoted and w.text.lower() in ("-asjob", "-asjob:$true") for w in args):
            self.starts.append("-AsJob")
        if name in ("cd", "chdir", "sl", "set-location", "pushd", "push-location"):
            named, rest = self._params(args, ("path", "literalpath", "pspath", "stackname"), ("passthru",))
            where = self._texts(named.get("path") or named.get("literalpath") or named.get("pspath") or rest)[:1]
            if name.startswith("push"):
                self._pushed += 1
                self._lines.append("(")
            if where:
                self._cd(where[0])
        elif name in ("popd", "pop-location"):
            if self._pushed:
                self._pushed -= 1
                self._lines.append(")")
        elif name in ("start-process", "saps", "start"):
            self._start_process(args)
        elif name in JOBS:
            self.starts.append("Start-ThreadJob" if name == "start-threadjob" else "Start-Job")
        elif name in ("iex", "invoke-expression"):
            named, rest = self._params(args, ("command",))
            text = " ".join(self._texts(named.get("command") or rest)) or self._piped(cmd, before)
            if text and self._depth < MAX_DEPTH:  # it runs in this scope: a cd in it stays
                self._depth += 1
                self._text(text)
                self._depth -= 1
        elif name in ("remove-item", "ri", "rm", "del", "erase", "rd", "rmdir"):
            if any(t.lower() in ("env:git_dir", "env:\\git_dir") for t in self._texts(args)):
                self._line("unset", "GIT_DIR")
        elif name in ("invoke-wmimethod", "iwmi", "invoke-cimmethod", "icim"):
            texts = [t.lower() for t in self._texts(args)]
            if "win32_process" in texts and "create" in texts:
                self.starts.append("Win32_Process Create")
        else:
            program = [name] if words[0].sub else (self._values(words[0]) or [""])
            self._program(program + self._texts(args), self._piped(cmd, before))

    def _piped(self, cmd, before):
        """The plain text piped into a command, "" for none."""
        return "\n".join(self._literal([before]) or []) if cmd.piped and before else ""

    def _assign(self, cmd):
        held = self._held(cmd) if cmd.words else None
        for name, op in cmd.assigns:
            var, _, field = name.partition(".")
            old = self._vars.get(var)
            if name == "env:git_dir":
                if held in ("", "$null"):
                    self._line("unset", "GIT_DIR")
                else:
                    self._line("export", "GIT_DIR=" + (held if held and isinstance(held, str) and not op else UNKNOWN))
            elif field:
                if isinstance(old, dict):
                    old[field] = [UNKNOWN] if op and op != "+" else (old.get(field, []) if op else []) + _listed(held)
            elif not op:
                self._vars[var] = held
            elif op == "+" and isinstance(old, dict) and isinstance(held, dict):
                self._vars[var] = {**old, **held}
            elif op == "+" and isinstance(old, list):
                self._vars[var] = old + _listed(held)
            elif op == "+" and isinstance(old, str) and held is not None and not isinstance(held, dict):
                self._vars[var] = old + " ".join(_listed(held))
            else:
                self._vars[var] = None

    def _cd(self, where):
        self._line("cd", re.sub(r"^(?:Microsoft\.PowerShell\.Core\\)?FileSystem::", "", where) if where != "-" else UNKNOWN)

    def _start_process(self, args):
        named, rest = self._params(args, START_VALUES, START_SWITCHES)
        file = named.get("filepath") or named.get("path") or named.get("pspath")
        if not file:
            file, rest = rest[:1], rest[1:]
        file = (self._texts(file) or [""])[0]
        if re.match(r"https?://", file, re.I):  # opens a page in the browser
            return
        if "wait" not in named or any(t.lower() in ("$false", "0") for t in self._texts(named["wait"])):
            self.starts.append("Start-Process")
        given = self._texts(named.get("argumentlist") or named.get("args") or rest)
        folder = self._texts(named.get("workingdirectory", []))[:1]

        def run():
            if folder:
                self._cd(folder[0])
            self._program([file] + _split(" ".join(given)))
        self._group(run)

    def _program(self, words, piped=""):
        """A program with its arguments, as strings."""
        if not words:
            return
        name, args = stem(words[0]), words[1:]
        if name in ("powershell", "pwsh"):
            self._group(self._powershell, args, piped)
        elif name == "cmd":
            k = next((k for k, a in enumerate(args) if re.match(r"/[ckr]", a, re.I)), None)
            if k is not None:
                line = [args[k][2:]] * bool(args[k][2:]) + args[k + 1:]
                if len(line) > 1:  # PowerShell quotes an argument with a space again
                    line = [f'"{a}"' if (not a or re.search(r"\s", a)) and '"' not in a else a for a in line]
                self._group(self._cmd, " ".join(line))
        else:
            if name in ("nohup", "setsid", "disown"):
                self.starts.append(name)
            if name in SHELLS:
                k = next((k for k, a in enumerate(args[:-1]) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
                if k is not None:
                    self.scripts.append(args[k + 1])
            if name == "gh" and "stack" in args:
                self._line("gh", *args)  # gh.exe and a full path too
                return
            # a shell or wrapper can also hold a whole `gh stack` command in one string
            held = name in SHELLS | WRAPPERS and any(re.search(r"\bstack\b", a) for a in args)
            lines = []
            if held or any(re.search(r"\bpush\b", a) for a in args):
                k = 0  # the program alone gets its plain name: a folder or a branch may end in /git too
                if name in WRAPPERS:
                    k = next((k for k, a in enumerate(words) if stem(a) in SHELLS | {"git"}), 0)
                plain = stem(words[k])
                lines.append([*([name] if k else []), *words[1:k], plain if plain in SHELLS | {"git"} else words[k], *words[k + 1:]])
            if name in WRAPPERS and "stack" in args:
                # A wrapped gh gets a line of its own. The line above stays as it is: a ref may end in /gh, and so
                # may a wrapper's value, and rewriting either there would let a refused push through.
                lines += [[name, *words[1:k], "gh", *words[k + 1:]] for k, a in enumerate(words) if k and stem(a) == "gh"]
            for k, line in enumerate(lines):
                if line not in lines[:k]:
                    self._line(*line)

    def _powershell(self, args, piped):
        k = 0
        while k < len(args):
            m = re.fullmatch(r"(?:--?|/)(\w+)", args[k])
            if not m:
                break
            opt, k = m[1].lower(), k + 1
            if "command".startswith(opt) or opt in ("commandwithargs", "cwa"):
                break
            if "encodedcommand".startswith(opt) or opt == "ec":
                try:
                    return self._text(base64.b64decode("".join(args[k:k + 1])).decode("utf-16-le"))
                except ValueError:
                    return None
            if "file".startswith(opt):
                return None
            if opt == "wd" or len(opt) > 1 and "workingdirectory".startswith(opt):
                self._cd("".join(args[k:k + 1]))
                k += 1
            elif any(v.startswith(opt) for v in POWERSHELL_VALUES):
                k += 1
        text = " ".join(args[k:])
        self._text(piped if text.strip() in ("", "-") else text)

    def _cmd(self, line):
        """A command line of cmd.exe."""
        line = line.strip()
        if line.startswith('"') and line.endswith('"') and line.count('"') == 2 and re.search(r"\s", line):
            line = line[1:-1]  # cmd /c drops the quotes around the whole line
        for part in _cmd_parts(line):
            self._cmd_part(part, line)

    def _cmd_part(self, part, line):
        while part and part[0].lower().lstrip("@") in ("", "call", "do", "else"):
            part = part[1:]
        if not part:
            return
        first = part[0].lower().lstrip("@")
        if first == "for":  # its command stands behind `do`, in a part of its own when the brackets are cmd's
            k = next((k for k, w in enumerate(part) if w.lower() == "do"), None)
            if k is not None:
                self._cmd_part(part[k:], line)
            return
        if first == "if":
            k = 1
            while k < len(part) and part[k].lower() in ("/i", "not"):
                k += 1
            test = part[k].lower() if k < len(part) else ""
            k += 2 if test in ("exist", "errorlevel", "defined", "cmdextversion") else 1 if "==" in test[1:] else 3
            if part[k:]:
                self._cmd_part(part[k:], line)
            return
        if first in ("cd", "chdir", "pushd"):
            where = [w for w in part[1:] if w.lower() != "/d"]
            if first == "pushd":
                self._pushed += 1
                self._lines.append("(")
            if where:
                self._cd(" ".join(where))
        elif first == "popd":
            if self._pushed:
                self._pushed -= 1
                self._lines.append(")")
        elif first == "set":
            m = re.fullmatch(r"GIT_DIR=(.*)", " ".join(part[1:]), re.I | re.S)
            if m:
                self._line(*(("export", "GIT_DIR=" + m[1]) if m[1] else ("unset", "GIT_DIR")))
        elif first == "start":
            self._cmd_start(part[1:], line)
        else:
            self._program([part[0].lstrip("@")] + part[1:])

    def _cmd_start(self, args, line):
        k, wait, folder = 0, False, None
        title = re.search(r'\bstart\s+"([^"]*)"', line, re.I)  # the first word in quotes is the window's title
        if title and args and args[0] == title[1]:
            k = 1
        while k < len(args) and args[k].startswith("/"):
            opt = args[k].lower()
            wait = wait or opt in ("/w", "/wait")
            if opt in ("/d", "/node", "/affinity", "/machine"):
                k += 1
                folder = "".join(args[k:k + 1]) if opt == "/d" else folder
            k += 1
        if k < len(args) and re.match(r"https?://", args[k], re.I):
            return
        if not wait:
            self.starts.append("cmd's start")

        def run():
            if folder:
                self._cd(folder)
            self._program(args[k:])
        self._group(run)


def _unassigned(cmd):
    """The command on the right of an assignment."""
    right = Command()
    right.words, right.call = cmd.words, cmd.call
    return right


def _cmd_parts(line):
    """The commands of a cmd.exe line as word lists: & | ( ) and line ends part them outside double quotes, ^ escapes,
    and a %NAME% is kept as $NAME."""
    parts, words, word, quoted, skip, i = [], [], None, False, False, 0  # skip: the next word is a file to write to

    def end_word():
        nonlocal word, skip
        if word is not None and not skip:
            words.append(re.sub(r"%([^%\s]+)%", r"$\1", word))
        word, skip = None, skip and word is None

    while i < len(line):
        c = line[i]
        if c == '"':
            quoted, word = not quoted, word or ""
        elif c == "^" and not quoted:
            i += 1
            word = (word or "") + line[i:i + 1].strip("\r\n")
        elif not quoted and c in " \t":
            end_word()
        elif not quoted and c in "&|()\r\n":
            end_word()
            parts.append(words)
            words = []
        elif not quoted and c in "<>":
            if word and word.isdigit():  # the stream: 2>
                word = None
            end_word()
            m = re.compile(r"[<>]+(&\d)?").match(line, i)
            i, skip = m.end() - 1, not m[1]
        else:
            word = (word or "") + c
        i += 1
    end_word()
    return [p for p in parts + [words] if p]


def _listed(held):
    """What a variable holds (Reading._held) as a list of strings."""
    return [held] if isinstance(held, str) else held if isinstance(held, list) else [UNKNOWN]


def _path(cmd):
    """The path that `Get-Command git` or `Join-Path $dir git.exe` gives, "" for another command."""
    words = [w.text for w in cmd.words]
    plain = [w for w in words[1:] if not w.startswith("-")]
    if not plain or cmd.words[0].quoted or cmd.target:
        return ""
    if words[0].lower() in ("get-command", "gcm"):
        return plain[0]
    return UNKNOWN + "/" + plain[-1] if words[0].lower() == "join-path" else ""
