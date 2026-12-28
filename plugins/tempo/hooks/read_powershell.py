"""Reads a command of the PowerShell tool for the two checks of guard_bash.py. Not a hook itself.

`Reading(command)` gives:
- `shell`: the pushes of the command as POSIX shell lines, with the `cd`s and GIT_DIR changes before them, which
  guard_push.py then reads as it reads a Bash command. A word that PowerShell would fill in at run time keeps its `$`,
  so the push check says that it cannot read it.
- `starts`: each start of a process that outlives the command, as words for the refusal.
- `scripts`: the scripts given to `bash -c` and the like, which guard_spawn.py reads as Bash.

It reads quotes ('', "", here-strings), backtick escapes, comments, variables that hold a plain string or list,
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
ASSIGN = re.compile(r"(?:\[[\w.\[\], ]+\]\s*)?\$(?:\{([^}\n]*)\}|([\w:.]+))\s*(?:[-+*/%]|\?\?)?=(?!=)")
# keywords whose block ends the statement, so that a command may follow it on the same line
BLOCKS = {"if", "elseif", "else", "foreach", "for", "while", "do", "switch", "try", "catch", "finally", "trap",
          "function", "filter", "begin", "process", "end", "param", "until"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
JOBS = {"start-job", "sajb", "start-threadjob"}
PROCESS_START = re.compile(r"\[(?:system\.)?diagnostics\.process\]::start\b", re.I)
START_VALUES = ("filepath", "path", "pspath", "argumentlist", "args", "credential", "workingdirectory",
                "redirectstandarderror", "redirectstandardinput", "redirectstandardoutput", "verb", "windowstyle",
                "environment")
START_SWITCHES = ("wait", "passthru", "nonewwindow", "loaduserprofile", "usenewenvironment", "whatif", "confirm")
POWERSHELL_VALUES = ("executionpolicy", "ep", "windowstyle", "version", "inputformat", "outputformat", "of",
                     "configurationname", "configurationfile", "custompipename", "settingsfile", "psconsolefile")


class Word:
    """One word: its text without quotes and escapes; `quoted` when it starts in a quote; `joined` when a comma stands
    before it; `sub`, the commands inside its brackets; `block`, the ones of a script block."""
    def __init__(self):
        self.text, self.quoted, self.joined, self.sub, self.block = "", False, False, None, None


class Command:
    def __init__(self, piped=False):
        self.words, self.call, self.background, self.redirected = [], False, False, False
        self.piped, self.assigns = piped, None

    @property
    def expression(self):
        """The first word is a value, not the name of a command (`'git push'`, `$x`, `(...)`)."""
        first = self.words[0]
        return not self.call and (first.quoted or first.text[:1] in ("$", "[", "@"))


def parse(text):
    """The commands of a PowerShell text."""
    return _commands(text, 0, "", 0)[0]


def _commands(s, i, closer, nest):
    """The commands from s[i] up to the bracket `closer`, and the place after it."""
    out, cmd, word, n = [], Command(), None, len(s)
    joined = skip = False  # a comma came before the next word; the next word is the target of a redirection

    def end_word():
        nonlocal word, joined, skip
        if word is not None:
            if skip:
                skip = False
            else:
                word.joined, joined = joined and bool(cmd.words), False
                cmd.words.append(word)
        word = None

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
            i += 1
        elif c == "|":
            end_command(piped=s[i + 1:i + 2] != "|")
            i += 1 if s[i + 1:i + 2] != "|" else 2
        elif c == "&":
            if s[i + 1:i + 2] == "&":
                end_command()
                i += 2
            elif start:
                cmd.call = True
                i += 1
            else:
                end_word()
                cmd.background = True
                end_command()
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
        elif start and not cmd.call and c in "[$" and cmd.assigns is None and (m := ASSIGN.match(s, i)):
            cmd.assigns = (m[1] or m[2]).lower()
            i = m.end()
        elif c == "$" and s[i + 1:i + 2] == "{":
            word = word or Word()
            close = s.find("}", i)
            close = n if close < 0 else close
            word.text += "$" + s[i + 2:close]
            i = close + 1
        elif nest < MAX_NEST and (c == "(" or c in "$@" and s[i + 1:i + 2] == "("):
            word = word or Word()
            sub, i = _commands(s, i + (1 if c == "(" else 2), ")", nest + 1)
            word.sub = (word.sub or []) + sub
            word.text += UNKNOWN
        elif nest < MAX_NEST and (c == "{" or c == "@" and s[i + 1:i + 2] == "{"):
            word = word or Word()
            sub, i = _commands(s, i + (1 if c == "{" else 2), "}", nest + 1)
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
        """The strings a word stands for: itself, a variable's or a list's plain strings, or one with a `$`."""
        if word.sub and word.text == UNKNOWN and not word.quoted:
            found = self._literal(word.sub)
            return [word.text] if found is None else found
        m = VARIABLE.fullmatch(word.text)
        if m:
            return self._vars.get((m[1] or m[2]).lower(), ["$" + (m[1] or m[2])])
        return [word.text]

    def _literal(self, cmds):
        """The strings of commands that are only strings and lists of them, else None."""
        out = []
        for cmd in cmds:
            for k, w in enumerate(cmd.words):
                if cmd.assigns or cmd.call or k and not w.joined or w.block:
                    return None
                if w.sub:
                    inner = self._literal(w.sub) if w.text == UNKNOWN and not w.quoted else None
                    if inner is None:
                        return None
                    out += inner
                elif w.quoted and "$" not in w.text:
                    out.append(w.text)
                else:
                    return None
        return out

    def _name(self, cmd):
        """The program or cmdlet a command runs, "" for an expression."""
        if not cmd.words or cmd.expression:
            return ""
        first = cmd.words[0]
        if first.sub and len(first.sub) == 1:  # & (Get-Command git) ..., & (gcm git).Source ...
            inner = [w.text for w in first.sub[0].words]
            if len(inner) > 1 and inner[0].lower() in ("get-command", "gcm"):
                return next((stem(w) for w in inner[1:] if not w.startswith("-")), "")
        return stem((self._values(first) or [""])[0])

    def _params(self, words, values, switches=()):
        """(the parameters by full name: their words, the other words) of a cmdlet call. PowerShell takes any start of
        a name that fits one parameter."""
        named, rest, k = {}, [], 0
        while k < len(words):
            w = words[k]
            k += 1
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
        if name in ("return", "exit", "throw", "else", "do") and not cmd.call:  # what follows is the command
            inner = Command(cmd.piped)
            inner.words, inner.background = words[1:], cmd.background
            return self._command(inner, before)
        for w in words:
            if w.sub:
                self._all(w.sub)
            if w.block:
                (self._group if name in JOBS else lambda run, a: run(a))(self._all, w.block)
        if cmd.background:
            self.starts.append("a trailing &")
        if cmd.assigns:
            self._assign(cmd)
        if not words:
            return
        if cmd.expression:
            if PROCESS_START.match(words[0].text):
                self.starts.append("[Diagnostics.Process]::Start")
                given = self._literal(words[0].sub or []) or [""]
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
        found = self._literal([_unassigned(cmd)]) if cmd.words else None
        if cmd.assigns == "env:git_dir":
            if found == [""] or [w.text.lower() for w in cmd.words] == ["$null"]:
                self._line("unset", "GIT_DIR")
            else:
                self._line("export", "GIT_DIR=" + (found[0] if found else UNKNOWN))
        elif found is None:
            self._vars.pop(cmd.assigns, None)
        else:
            self._vars[cmd.assigns] = found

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
        if "wait" not in named or any(w.text.lower() in ("$false", "0") for w in named["wait"]):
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
            if any(re.search(r"\bpush\b", a) for a in args):
                self._line(*(stem(a) if stem(a) in SHELLS | {"git"} else a for a in words))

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
            while part and part[0].lower().lstrip("@") in ("", "call"):
                part = part[1:]
            if not part:
                continue
            first = part[0].lower().lstrip("@")
            if first in ("if", "for"):  # the command is somewhere behind the condition
                k = next((k for k, w in enumerate(part) if k and stem(w) in ("git", "start", "cmd", "powershell", "pwsh")), None)
                if k is None:
                    continue
                part = part[k:]
                first = part[0].lower()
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
