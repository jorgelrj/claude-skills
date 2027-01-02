#!/usr/bin/env python3
"""TEMPO run: run one test, build or lint command and print a short summary instead of its output.

Agents run every verification command through this script. The command runs in a
detached worker, so a Bash call never outlives the Bash default timeout or the 3-minute
cap Claude Code puts on commands in async subagents. The call blocks for up to --max seconds. A run that
finishes in time prints its summary; a longer one prints RUNNING and exits 75, and
the agent calls `wait` with the printed ID until the summary comes. `wait` exits 0 while
the run goes on: that is a normal answer, not a pass. Nothing else
polls: no background runs, no sleep loops, no reading of the log to see if it ended.

Same run twice. With --task, a command this task already runs, or already passed, is not run again:
  JOINED   the same command line still runs in this folder, on the same clean commit: nothing starts, this call waits on it
  REUSED   the newest run of the same command line on this same commit passed, both trees clean: its summary is printed
           again. Tests (a known runner, or commands.test, test_one, test_local, test_related) passed in any worktree of
           the repo; typecheck and lint commands only in this one, since a later step may read what they built
"Same" includes the environment the command gets (the caller's, without what only names the terminal or the session), and
a run whose tree changed after its command started, even if it changed back, is neither joined nor reused.
Nothing else is reused: no build, target, install or script. A run that failed, was killed or was stopped is never
reused, nor is a pass that is older than such a failure. So after a shell that died, run the same command again.
--again always starts a new run: for a flake check or a timing comparison.

Admission. A run is heavy, a check, or neither, and waits only when it is heavy or a check. Each kind has its
own machine-wide slots:
  heavy   whole suites, platform targets and builds: default CPUs / 6, at least 1 (limits.heavy_slots, env
          TEMPO_HEAVY_SLOTS or --slots)
  check   typecheck, lint and analyze: default CPUs / 4 or one per 12 GB of memory, the lower, at least 1
          (limits.check_slots, env TEMPO_CHECK_SLOTS)
A heavy command that is known to be short has one slot more (limits.quick_slots, default 1; 0 turns it off), so it does
not queue behind a suite: its last run in this checkout, or a worktree of it, took under QUICK seconds. The first run
of a command, and one whose last run was longer, take the heavy slots only.
The wait happens inside the worker and is reported as WAITED. Scoped test runs (one package, a few test files) take
no slot and never wait.

--lock NAME holds a machine-wide lock of that name for the whole run, so runs that write one shared
place (QA's Playwright install in <git.worktree_root>/.qa-tools) take turns instead of corrupting it.
The wait is reported as WAITED, like a slot's.

Load. Before it takes its slot, a heavy run or a check also waits while the machine is busy: the 1-minute load
average per CPU above limits.heavy_max_load (default 1.0; 0 turns it off), or free memory under
limits.heavy_min_free_mb (default 0, off). One waiter passes at a time (the lease `admit`), and one that had to wait
keeps the next back for the first SETTLE seconds of its command, so the load can catch up. After
limits.heavy_load_wait_minutes (default 20) with a free slot it starts anyway: a busy machine delays a run, never
blocks it. Env TEMPO_HEAVY_MAX_LOAD, TEMPO_HEAVY_MIN_FREE_MB and TEMPO_HEAVY_LOAD_WAIT_MINUTES override the config.
Windows has no load average: there only the memory check (GlobalMemoryStatusEx) holds a run.

Priority. A run that took a slot, and all it starts, runs at a lower CPU priority (limits.heavy_nice, default 10; 0
turns it off), so a suite that uses every CPU leaves the computer usable. On an idle machine it is as fast as before.

What is what (decide_pool), with or without --task. The command line is read one command at a time, shell scripts
it runs included. Heavy: the config's whole test command, a target's whole command, commands.build and
build_scoped, test-one or a target's scoped line with no test file (a whole test folder), and a known build
command. Check: commands.typecheck and lint (and their scoped lines), and a known typecheck, lint or analyze
command; a --watch form is neither. test-one with test files only is neither. --heavy makes any other line heavy,
except a configured typecheck or lint. A wrapper the script cannot read into (`npm run ci`, a script in another
language) needs --heavy or a config entry. A command run under a slot takes no second one (TEMPO_SLOT).

Leftovers. Every process a run starts carries TEMPO_RUN=<id> (and the task's
TEMPO_TAG and TEMPO_OWNER, see tempo_procs.py). When the command ends, anything it
left running (a test's emulator, chromedriver, a server it forgot) is stopped and
named in the summary as LEFTOVERS. Build daemons that make the next build faster
(Gradle, Kotlin) stay until the task's teardown; TEMPO_KEEP_DAEMONS sets that
pattern, and an empty value keeps nothing. A long-lived process that should outlive the
command (a dev server, an emulator for QA) is started with `tempo_procs.py start`.

Environment. With --task and a config that can be read, the command runs with the config's `env` exported first,
the same prefix `tempo_config.py cmd` prints (a line that already starts with it gets it once), so a raw command
finds the toolchain the config's commands find (fnm's pnpm, pub-cache's melos, rbenv's pod). worktree.before_run
steps get `env` plus worktree.env, as setup lines do. Every run, with or without a config, then puts the tree's own
tool folders first on PATH: each node_modules/.bin from the run folder up to the git top, and the Flutter SDK
FVM pins (.fvm/flutter_sdk/bin: the nearest from the run folder up, else the shallowest under the top, two levels
down). A folder that does not exist is left out.

Tree. --in DIR runs the command in DIR instead of the current folder; agents pass their worktree, since an agent's
Bash folder can reset to the main checkout between calls. TREE names the top of the tree the run used (AT:). With
--task and no --in, a run in a main checkout that has worktrees of this task (named <task-id>-...) is refused:
exit 2, WRONG TREE, nothing runs. `--in <main checkout>` runs there on purpose.

Usage: tempo_run.py [--task DIR] [--in DIR] [--heavy] [--slots N] [--lock NAME] [--label L] [--log-dir DIR] [--tail N]
                    [--timeout SECONDS] [--max SECONDS] [--again] -- COMMAND [ARG ...]
       tempo_run.py [--task DIR] wait ID [--max SECONDS]
       tempo_run.py [--task DIR] stop ID
       tempo_run.py --task DIR status
  status prints each run of the task: RUNNING for a live one, the RUN and TREE lines of an ended one.
  stop ends one run: its worker and every process marked with it, nothing else. It is the only way to
  cancel a run. Never pkill or killall: they match by name across the machine, and other tasks share it.
  --task names the task folder (.tempo/<task-id>), so teardown and sweep find what the run left.
  One COMMAND argument runs through bash -c (a command line from `tempo_config.py cmd`);
  several run as an argument list (on Windows through Git Bash too, so a .bat or .cmd program such as flutter starts). --max defaults to 110, inside the Bash tool's default 2-minute timeout; 0 blocks until the run ends.
Prints:
  RUN: <label>  EXIT: <code>  TIME: <m:ss>  WAITED: <m:ss>  LOG: <path>
  TREE: <sha> clean|dirty  AT: <top>   the git HEAD of the run's folder when it started, whether the tree had no
                            change (untracked files count) then and at the end, and the top folder of that tree; TREE: none outside git
  WAITED FOR: <who held the slot>; <load 14.2 / 10 CPUs | memory 900 MB free, under 2048>[, started at the
                            <m:ss> cap]   after a wait of a second or more
  BEFORE RUN: exit <n>: <step>   a worktree.before_run step that failed; the command ran anyway. The steps run at
                            the root of a linked worktree before each command, never in the main checkout
  FAILURES: <count shown>   then up to 40 failure lines, or FAILURES: NIL; only when EXIT is not 0
  TAIL:                     then the last --tail lines (default 25)
  CANNOT START: <program>: <why>   with EXIT 127, when the command could not be started (no such program)
  KILLED: signal <n>. ...   first line when the exit is 137 or 143 (SIGKILL, SIGTERM from outside), or the worker died
  JOINED: <label>  ID: <id>   first line, when the call waits on a run that was already going
  REUSED: <id>  ENDED: <date time>   first line, before the summary of the earlier run
or, while it runs (`wait` starts the line with `RUNNING (no result yet): `):
  RUNNING: <label>  ID: <id>  ELAPSED: <m:ss>  STATE: <waiting for a slot | waiting for <load ...> | running>
                            [  LOG QUIET: <m:ss>  LAST: <last log line>]   a running command whose log has not grown for
                            8 minutes (QUIET_MINUTES): it may have hung. Advisory: nothing is stopped
FAILURES are hints matched by pattern; EXIT decides whether the run passed.
QA cites an integrator's run instead of running it again only when its TREE is clean, its sha is QA's HEAD,
it passed and QA's tree is clean too.
--timeout defaults to 3 hours, so a hung run always ends; agents leave it off.
Exit: the command's exit code (128 + n when signal n ended it); 75 while it still runs, but 0 from
`wait`, whose RUNNING line is the answer; 124 when --timeout killed it;
2 on a usage error, a missing --in folder or a WRONG TREE.
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
FAILURE = re.compile(
    r"\[E\]|\bFAIL(ED|URE)?\b|\bfailed\b|Some tests failed|\bError:|error •|\bERROR\b|Exception|✗|✘|"
    r"Test failed|AssertionError|Expected:|panicked at|BUILD FAILED|exit code [1-9]",
    re.IGNORECASE)
KEEP_DAEMONS = re.compile(os.environ.get("TEMPO_KEEP_DAEMONS", r"GradleDaemon|KotlinCompileDaemon|kotlin-daemon") or "(?!x)x")
NOISE = re.compile(r"^\s*$|^\d+:\d+ \+\d+(?: ~\d+)?: (?:loading|All tests passed)", re.IGNORECASE)


TRAIL = re.compile(r"\s*(2>&1|\|\s*(tail|tee)\b[^|&;]*)\s*$")
EXPORT = re.compile(r"^\s*export\s[^;]*;")  # the env prefix `tempo_config.py cmd` prints
TESTS = r"[^-\s]\S*(?: [^-\s]\S*)*"  # test files only: with an option among them the line may be a target's scoped one


LAUNCHER = re.compile(r"^fvm (exec )?")  # shortcut: one project's launcher; a config key when a second one shows up


def parts(line):
    """The `&&` parts of a shell line, each without a leading `export ...;`, a launcher, or a trailing `2>&1`, `| tail ...`, `| tee ...`."""
    out = []
    for part in (line or "").split("&&"):
        part = EXPORT.sub("", part)
        while TRAIL.search(part):
            part = TRAIL.sub("", part)
        out.append(LAUNCHER.sub("", " ".join(part.split())))
    return out


def last_part(line):
    return parts(line)[-1]


DEFAULT_TIMEOUT = 10800  # 3 hours, /tempo:verify's value


FILE = re.compile(r".\.[A-Za-z]\w*(:\S*)?$")  # a_test.dart, a.test.ts, test_a.py::test_b, a_test.dart:12


def names_a_file(arg):
    """Whether a test argument names one file, not a folder (test/, test/widgets), an option or an option's value."""
    return not arg.startswith("-") and bool(FILE.search(re.split(r"[/\\]", arg)[-1]))


def whole_folder(part, line):
    """Whether `part` is test-one (or a target's scoped line) `line` with no test file in its {tests}: an empty one,
    folders only (test/), or options only (-j 4). That runs a package's whole test folder."""
    one = re.split(r"(\{[a-z_]+\})", last_part(line))
    if "{tests}" not in one:
        return False
    # the space before {tests} goes with it, so `flutter test` alone matches `flutter test {tests}`
    lit = [x.rstrip() if one[i + 1:i + 2] == ["{tests}"] else x for i, x in enumerate(one)]
    rx = "".join((r"(?P<tests>(?:\s.*?)?)" if x == "{tests}" else r"\S+") if i % 2 else re.escape(x)
                 for i, x in enumerate(lit))
    m = re.fullmatch(rx, part)
    return bool(m) and not any(names_a_file(a) for a in m.group("tests").split())


PM_OPT = (r"(?:(?:-C|--dir|--prefix|--filter|-F|--cwd|--workspace|workspace) \S+|-w \S+(?= run )|-w|--[\w-]+=\S+|-r|"
          r"--recursive|--parallel|--silent|--if-present)")
FOREACH = r"(?: workspaces foreach(?: -\S+(?: (?!run |exec )[^-\s]\S*)?)*)?"  # yarn's, with its flags
PM = rf"(?:npm|pnpm|yarn|bun){FOREACH}(?: {PM_OPT})*(?: run(?: (?:{PM_OPT}|-w \S+))*)?"
MANY = r"(?:turbo|nx (?:run-many|affected))(?: \S+)*?[ =,]"  # turbo run lint build, nx run-many -t lint,build


def tools(*patterns):
    return re.compile("(?:" + "|".join(patterns) + r")(?=[ ,])")


BUILDS = tools(PM + r" build(?::\S+)?", r"(?:next|vite|nx|astro|flutter|cargo|go|swift|dotnet) build", r"webpack|rollup|xcodebuild",
               r"nx run \S+:build(?::\S+)?", MANY + "build", r"melos (?:run )?build(?::\S+)?", r"make (?:\S*[-_:])?build(?:[-_:]\S*)?",
               r"mvnw?(?: \S+)*? (?:package|verify|install)", r"gradlew?(?: \S+)*? (?:\S*:)?(?:build|check|assemble\w*|bundle\w*)")
CHECKS = tools(r"tsc|vue-tsc|tsgo|eslint|knip|mypy|pyright|golangci-lint", r"biome (?:check|lint|ci)", r"python[\d.]* -m (?:mypy|pyright)",
               PM + r" (?:typecheck|type-check|check-types|lint|tsc|vue-tsc|tsgo|eslint|biome|knip)(?::\S+)?",
               r"(?:flutter|dart) analyze", r"(?:next|nx) lint", r"cargo (?:clippy|check)", r"go vet",
               r"nx run \S+:(?:lint|typecheck)(?::\S+)?", MANY + r"(?:lint|typecheck|type-check|check-types)",
               r"melos (?:run )?(?:analyze|lint|typecheck)(?::\S+)?", r"make (?:\S*[-_:])?(?:lint|typecheck|type-check|analyze|check)(?:[-_:]\S*)?",
               r"mvnw?(?: \S+)*? (?:compile|test-compile)", r"gradlew?(?: \S+)*? (?:\S*:)?(?:lint\w*|compile\w*)")
IDLE = re.compile(r" (?:--version|--help|--watch(?:All)?|(?P<w>-w))(?=[ =])")  # nothing to queue for: it does no work, or never ends
# what comes before the program that runs
PREFIX = re.compile(r"^(?:(?:if|then|else|elif|do|while|until|!|\{|exec|command|nohup|sudo|time(?: -p)?|env(?: -u \S+| -\S+)*|corepack|npx|bunx|--yes|-y|[A-Za-z_]\w*=\S*|"
                    r"fvm(?: exec)?|--no-install|--no|"
                    rf"(?:(?:pnpm|yarn)(?: {PM_OPT})*(?: run)?|bun run)(?= (?:turbo|nx|next|vite) )|"
                    rf"(?:npm|pnpm|yarn){FOREACH}(?: (?:-w [^-\s]\S*|{PM_OPT}))* (?:exec|dlx)(?: (?:-w [^-\s]\S*|{PM_OPT}))*(?: --)?|"
                    r"uv run(?: --\S+)*|poetry run|pipenv run|bundle exec|rbenv exec|"
                    r"timeout(?: -[ks] \S+| -\S+)* \S+|nice(?: -n \S+| -\S+)?|node(?: -\S+)*|melos exec(?: \S+)*? --) )+")


# what matters for the quotes, by the quote that is open; group 1: the end word of a heredoc
QUOTING = {"": re.compile(r"""\\.|(?<!<)<<(?!<)-?[ \t]*\\?["']?([\w.-]+)|(?<![^\s;&|()])#.*|["']"""),
           '"': re.compile(r"""\\.|\$\(cat <<-?[ \t]*\\?["']?([\w.-]+)|\""""), "'": re.compile("'")}
SHELL = re.compile(r"(?<![^\s;&|(/])(?:ba|z)?sh(?![\w.-])")


def lex(text):
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    return list(lexer)


def lines(text):
    """The words of each logical line of a shell text, operators as words of their own, comments left out."""
    text = text.replace("\\\n", " ")
    if tempo_os.WINDOWS:
        text = text.replace("\\", "/")  # C:\x\tsc.cmd: posix shlex would eat the separators
    # $'it\'s' as a plain quoted word: shlex does not know the form
    text = re.sub(r"\$'((?:\\.|[^'\\\n])*)'", lambda m: "'" + re.sub(r"\\.", " ", m[1]) + "'", text)
    held, quote, rows, at = "", "", text.split("\n"), 0
    while at < len(rows):
        row, pos, ends = rows[at], 0, []
        held += row + "\n"
        at += 1
        while m := QUOTING[quote].search(row, pos):  # each line once: shlex waits for the quote to close
            pos = m.end()
            if m.lastindex:
                ends.append(m[1])
            elif m[0] in ('"', "'"):
                quote = "" if quote else m[0]
        if not SHELL.search(row):  # a shell runs its heredoc: read it; anything else takes it as data
            for end in ends:  # skip to its end, when it has one
                at = next((j + 1 for j in range(at, len(rows)) if rows[j].strip() == end), at)
        if not quote:
            try:
                words = lex(held)
            except ValueError:
                continue
            held = ""
            yield words
    for row in held.split("\n"):  # a quote never closed: line by line, rather than drop what follows
        try:
            yield lex(row)
        except ValueError:
            pass


def commands(text, folder=None, depth=0):
    """Each command a shell text runs, as `<program> <args>` (a blank inside a word is \\x01): the program's base name,
    launchers taken off, `cd` and output filters left out, and `bash -c` texts and shell scripts read into (from
    `folder`; None: no script is read)."""
    out = []
    for words in lines(text or ""):
        one, redirect = [], False
        for w in [*words, ";"]:
            if w and set(w) <= set(";&|()<>"):
                if "<" in w or ">" in w:  # a redirect: neither its number nor its target is an argument
                    if one and one[-1].isdigit():
                        one.pop()
                    redirect = True
                    continue
                redirect = False
                line = PREFIX.sub("", " ".join(x.replace(" ", "\x01").replace("\n", "\x01") or "\x01" for x in one) + " ").split()
                one = []
                if not line:
                    continue
                program = re.sub(r"(?i)\.(?:cmd|bat|exe|ps1)$", "", re.split(r"[/\\]", line[0])[-1])
                args = line[1:]
                script = None
                if program in ("cd", "pushd"):
                    if folder is not None and args:
                        folder = os.path.join(folder, os.path.expanduser(args[-1].replace("\x01", " ")))
                    continue
                if program in ("export", "set", "tail", "head", "tee"):
                    continue
                if program in ("sh", "bash", "zsh"):
                    at = next((i for i, a in enumerate(args)  # `-o pipefail`: the value of an option is no script
                               if not a.startswith(("-", "+")) and not (i and re.fullmatch(r"[-+]\w*[oO]", args[i - 1]))), None)
                    if at is not None and any(re.fullmatch(r"-\w*c\w*", a) for a in args[:at]):
                        if depth < 3:
                            out += commands(args[at].replace("\x01", " "), folder, depth + 1)
                        continue
                    script = args[at] if at is not None else None
                elif program in ("source", "."):
                    script = args[0] if args else None
                elif line[0].endswith(".sh"):
                    script = line[0]
                if script and folder is None and program in ("sh", "bash", "zsh", "source", "."):
                    # no script read: `bash x.sh` is named as ./x.sh is
                    out.append(" ".join([re.split(r"[/\\]", script)[-1], *args[args.index(script) + 1:]]))
                    continue
                if script and folder is not None and depth < 3:
                    path = script.replace("\x01", " ")
                    if tempo_os.WINDOWS:
                        path = re.sub(r"^/([A-Za-z])/", lambda m: m[1].upper() + ":/", path)
                    try:
                        with open(os.path.join(folder, path), encoding="utf-8", errors="replace") as f:
                            out += commands(f.read(65536), folder, depth + 1)
                        continue
                    except OSError:
                        pass
                out.append(" ".join([program, *args]))
            elif redirect:
                redirect = False
            else:
                one.append(w)
    return out


def fits(command, template):
    """Whether a command of the line is the config's command `template` (as commands() gives it)."""
    bits = re.split(r"\{[a-z_]+\}", template)
    return any(b.strip() for b in bits) and bool(re.fullmatch(".+".join(map(re.escape, bits)), command))


def kind_of(command):
    """"heavy" for a known build, "check" for a known typecheck, lint or analyze, else None."""
    for kind, known in (("heavy", BUILDS), ("check", CHECKS)):
        m = known.match(command + " ")
        if not m or m.group().endswith(":watch"):
            continue
        # to a package manager -w (before any `--`) names a workspace; to tsc and the bundlers it is watch
        manager = re.match(r"(?:npm|pnpm|yarn|bun) (?!.*(?:tsc|tsgo)$)", m.group())
        if all(i["w"] and manager and " -- " not in command[m.end():i.start() + 1] for i in IDLE.finditer(command + " ", m.end())):
            return kind
    return None


def decide_pool(cmd, flag, cfg, where=None):
    """The slots the run queues for: "heavy", "check" or None (see "What is what" above). None too for
    tempo_integrate.py and tempo_branches.py, which run their commands through this script or hand them over as
    arguments; a fold's --check runs directly, so it queues as a check."""
    line = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
    seen = commands(line, where or os.getcwd())
    named = commands(line)  # no script read: a config command that is a script matches by its name
    for words in (x.split() for x in seen):
        script = next((os.path.basename(w) for w in words[:3] if os.path.basename(w) in ("tempo_integrate.py", "tempo_branches.py")), None)
        if script:
            return "check" if script == "tempo_branches.py" and "--check" in words else None
    every = parts(line)
    part = every[-1]
    c, targets = cfg.get("commands") or {}, cfg.get("targets") or []
    checks = [t for t in (commands(c.get(k)) for k in ("typecheck", "lint", "typecheck_scoped", "lint_scoped")) if t]
    # any part: a whole suite chained in front of a lint still needs its slot
    wholes = [t[-1] for t in (commands(x) for x in [c.get("test"), c.get("build"), c.get("build_scoped")] + [t.get("command") for t in targets]) if t]
    wholes = [w for w in wholes if w not in [t[-1] for t in checks]]
    scoped = [x for x in [c.get("test_one"), c.get("test_local")] + [t.get("scoped_command") for t in targets] if x]
    kinds = {kind_of(x) for x in seen}
    if "heavy" in kinds or any(fits(x, w) for x in seen + named for w in wholes) or any(whole_folder(p, x) for p in every for x in scoped):
        return "heavy"
    configured = any(len(t) == len(x) and all(map(fits, x, t)) for x in (seen, named) for t in checks)
    one = re.split(r"(\{[a-z_]+\})", last_part(c.get("test_one")))  # placeholders land on the odd indexes
    rx = "".join((f"(?P<tests>{TESTS})" if x == "{tests}" else r"\S+") if i % 2 else re.escape(x) for i, x in enumerate(one))
    m = "{tests}" in one and re.fullmatch(rx, part)
    files_only = m and all(names_a_file(a) for a in m.group("tests").split())  # a folder among them runs all it holds
    if flag and not configured and not files_only:
        return "heavy"
    return "check" if configured or "check" in kinds or any(fits(x, t[-1]) for x in seen + named for t in checks) else None


def git_dirs(cwd):
    """(top folder, git dir, common git dir) of the git tree holding cwd, each None outside git. A linked worktree has
    its own git dir; the main checkout's git dir is the common one."""
    def git(*a):
        r = subprocess.run(["git", "rev-parse", "--path-format=absolute", *a], cwd=cwd, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else None
    try:
        return git("--show-toplevel"), git("--git-dir"), git("--git-common-dir")
    except (OSError, subprocess.TimeoutExpired):
        return None, None, None


def env_prefix(env):
    """The `export K="v" ...; ` prefix for an env map, as tempo_config.py's env_prefix writes it: double quotes, so a
    ${VAR} in a value still expands in the shell. The two SHALL stay the same (test_run checks it)."""
    if not env:
        return ""
    def dq(v):
        return '"' + re.sub(r'(["\\`])', r"\\\1", str(v)) + '"'
    return "export " + " ".join(f"{k}={dq(v)}" for k, v in env.items()) + "; "


def bash_path(p):
    """A folder as bash on this machine writes it in PATH: C:/x is /c/x under Git Bash, whose PATH splits on colons."""
    s = Path(p).as_posix()
    return re.sub(r"^([A-Za-z]):", lambda m: "/" + m.group(1).lower(), s) if tempo_os.WINDOWS else s


FVM_BIN = Path(".fvm") / "flutter_sdk" / "bin"


def tool_dirs(where, top):
    """The tree's own tool folders, first on a run's PATH: each node_modules/.bin from `where` up to `top`, nearest
    first, then the FVM-pinned Flutter SDK (nearest from `where` up, else the shallowest under `top`, two levels down).
    Only folders that exist; outside git (`top` None) only `where` itself is looked at."""
    where = Path(where).resolve()  # git names the top by its real path (/private/var on macOS, not /var)
    root = Path(top).resolve() if top else where
    chain = [where]
    if root in where.parents:
        chain += [d for d in where.parents if d == root or root in d.parents]
    out = [d / "node_modules" / ".bin" for d in chain if (d / "node_modules" / ".bin").is_dir()]
    fvm = next((d / FVM_BIN for d in chain if (d / FVM_BIN).is_dir()), None)
    if fvm is None and top:  # outside git there is no tree to search
        try:
            fvm = next(iter(sorted(root.glob(f"*/{FVM_BIN.as_posix()}")) + sorted(root.glob(f"*/*/{FVM_BIN.as_posix()}"))), None)
        except OSError:
            fvm = None
    return out + ([fvm] if fvm else [])


def with_env(cmd, env, dirs):
    """The run's command with the config's env exported first and the tree's tool folders put first on PATH. Nothing to
    add: `cmd` as it is. Otherwise one bash line (an argument list is quoted into one), which tempo_os.command runs."""
    pre = env_prefix(env)
    path = f'export PATH="{":".join(bash_path(d) for d in dirs)}:$PATH"; ' if dirs else ""
    if not pre and not path:
        return list(cmd)
    line = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
    if pre and line.startswith(pre):  # a line from `tempo_config.py cmd` already exports it: the tool folders go after
        return [pre + path + line[len(pre):]]  # it, so its own PATH entries never come before them
    return [pre + path + line]


def wrong_tree(task, where):
    """This task's worktrees when `where` is in a main checkout that has some (named <task-id>-...), else None: a run
    there would test the main checkout's HEAD, not the task's."""
    top, gdir, common = git_dirs(where)
    if not top or gdir != common:
        return None
    try:
        out = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=where, capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    tid = Path(task).resolve().name
    mine = [x[9:] for x in out.splitlines() if x.startswith("worktree ") and Path(x[9:]).name.startswith(tid + "-")]
    return mine or None


def before_run(cmds, cwd, prefix=""):
    """Runs worktree.before_run at the root of the linked worktree holding cwd; never in a main checkout or outside git.
    Each step gets `prefix` (the env export). Returns a BEFORE RUN line for each step that failed."""
    if not cmds:
        return []
    top, gdir, common = git_dirs(cwd)
    if not top or gdir == common:  # the main checkout has one git dir; a linked worktree has its own
        return []
    bad = []
    for c in cmds:
        try:
            code = subprocess.run(tempo_os.shell(prefix + c), cwd=top, capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=60).returncode
        except (OSError, subprocess.TimeoutExpired):
            code = "timeout"
        if code:
            bad.append(f"BEFORE RUN: exit {code}: {c}"[:300])
    return bad


def tree(cwd):
    """(HEAD sha, clean) of the git tree at cwd, or (None, None) outside git. Untracked files make it dirty."""
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=30)
        if head.returncode:
            return None, None
        # the task folder is TEMPO's own; no lock, so a parallel agent's git add never fails on index.lock
        st = subprocess.run(["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal", "--", ":/", ":(top,exclude).tempo"],
                            cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        return head.stdout.strip(), st.returncode == 0 and not st.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None, None


def stamp(top):
    """A hash of the times and sizes of the tracked files: it differs after an edit, even one put back since. "" when unknown."""
    try:
        r = subprocess.run(["git", "ls-files", "-z", "--", ":/", ":(top,exclude).tempo"], cwd=top, capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if r.returncode:
        return ""
    h = hashlib.sha256()
    for name in r.stdout.split(b"\0"):
        try:
            s = os.lstat(os.path.join(top, os.fsdecode(name))) if name else None
        except (OSError, ValueError):
            s = None
        h.update(name + (b"\0%d %d %d\n" % (s.st_mtime_ns, s.st_ctime_ns, s.st_size) if s else b"\0-\n"))
    return h.hexdigest()


# what names the terminal, the shell or the Claude session, not the setup a command runs in
SESSION_ENV = re.compile(r"_|PWD|OLDPWD|SHLVL|AI_AGENT|CLAUDE.*|TEMPO_(?:TAG|OWNER|RUN)|TERM|TERM_(?:PROGRAM|SESSION).*|COLORTERM|LC_TERMINAL.*|COLUMNS|LINES|"
                         r"WINDOWID|STY|WINDOW|(?:TMUX|ITERM|HERDR|HC|KITTY|WEZTERM|GHOSTTY|SSH|XPC|VSCODE)_.*|TMUX|WT_SESSION|STARSHIP_.*|OSC7577_TOKEN|"
                         r"SECURITYSESSIONID|__CF.*|TEMPO_SLOT")


TOOL_DIR = re.compile(r"[\\/](?:node_modules[\\/]\.bin|\.fvm[\\/]flutter_sdk[\\/]bin)[\\/]?$")


def surroundings(env, own):
    """A hash of the environment a command inherits: the same line may pass against one API_URL and fail against another.
    What tempo_run.py adds itself is left out, so a run started inside another one (the integrate's) compares equal: the
    config's env (own), unless a value builds on the inherited one, and the tool folders at the front of PATH. Empty
    variables never reach the command."""
    env = {k: v for k, v in env.items() if v and (k not in own or re.search(rf"\$\{{?{re.escape(k)}\b", str(own[k])))}
    if env.get("PATH"):
        dirs = env["PATH"].split(os.pathsep)
        while dirs and TOOL_DIR.search(dirs[0]):
            dirs.pop(0)
        env["PATH"] = os.pathsep.join(dirs)
    rows = sorted(f"{k}={v}" for k, v in env.items() if not SESSION_ENV.fullmatch(k))
    return hashlib.sha256("\0".join(rows).encode("utf-8", "surrogatepass")).hexdigest()


def tree_line(opts):
    if not opts.get("head"):
        return "TREE: none"
    at = f"  AT: {Path(opts['top']).as_posix()}" if opts.get("top") else ""
    return f"TREE: {opts['head']} {'clean' if opts.get('clean') else 'dirty'}{at}"


def killed_line(sig):
    return f"KILLED: signal {sig}. Stopped from outside, not a test failure. Run it again once."


def run_end(run, opts, code, seconds, waited=0.0, killed=False, leftovers=0, load_wait=0.0):
    """One line in the task's events.jsonl for a run that ended, with the machine's load, to see what queues and what dies."""
    if not opts.get("task"):
        return
    try:
        load = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):  # Windows has no load average
        load = None
    tempo_procs.event(opts["task"], ev="run-end", id=run.name, exit=code, seconds=round(seconds), waited=round(waited),
                      load_wait=round(load_wait), load1=load, killed=killed, leftovers=leftovers, head=opts.get("head"), clean=opts.get("clean"))


def clock(seconds):
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


def note_of(label):
    """What the wait line of a run that waits says about the holder."""
    return f"{' '.join(label.split())} | pid {os.getpid()} | {os.getcwd()} | since {time.strftime('%H:%M:%S')}"


def holder_of(name):
    import tempo_state  # inside functions: it imports tempo_procs at the top
    held = tempo_state.leased(name)
    return (held or {}).get("note") or "another run"


def take_lock(name, label, on_wait=None):
    """Hold the named lock `name`; return (the lease, who held it when we started waiting)."""
    import tempo_state
    held = tempo_state.lease(f"run:{name}", wait=0, note=note_of(label))
    if held.__enter__():
        return held, None
    held.__exit__(None, None, None)
    holder = holder_of(f"run:{name}")
    if on_wait:
        on_wait(holder)
    held = tempo_state.lease(f"run:{name}", note=note_of(label))
    held.__enter__()
    return held, holder


def release(held):
    """Give a lease back. One that cannot be given back is free anyway once this process ends."""
    import tempo_state
    with contextlib.suppress(tempo_state.StoreError):
        held.__exit__(None, None, None)


def clean(line):
    line = ANSI.sub("", line.rstrip("\n"))
    return line.split("\r")[-1]  # progress lines rewrite themselves with \r: keep the last state


def summary(log, tail):
    lines = [clean(x) for x in log.read_text(encoding="utf-8", errors="replace").splitlines()]
    lines = [x for x in lines if not NOISE.match(x)]
    seen, fails = set(), []
    for x in lines:
        if FAILURE.search(x) and x not in seen:
            seen.add(x); fails.append(x[:300])
    return fails[:40], len(fails), [x[:300] for x in lines[-tail:]]


def default_slots(limits=None, env=None):
    """Heavy slots: env TEMPO_HEAVY_SLOTS, then limits.heavy_slots (above 0), then CPUs / 6, at least 1."""
    env = os.environ if env is None else env
    for v in (env.get("TEMPO_HEAVY_SLOTS") or None, (limits or {}).get("heavy_slots") or None):
        try:
            if v is not None and int(v) > 0:
                return int(v)
        except (TypeError, ValueError):
            continue
    return max(1, (os.cpu_count() or 4) // 6)


def total_mb():
    """This machine's memory in MB, or None where it cannot be read."""
    if tempo_os.WINDOWS:
        mem = tempo_os.memory()
        return mem[0] if mem else None
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // 2 ** 20
    except (OSError, ValueError, AttributeError):
        return None


def check_slots(limits=None, env=None):
    """Check slots: env TEMPO_CHECK_SLOTS, then limits.check_slots (above 0), then the lower of CPUs / 4 and one per
    12 GB of memory, at least 1. A typecheck takes several GB."""
    env = os.environ if env is None else env
    for v in (env.get("TEMPO_CHECK_SLOTS") or None, (limits or {}).get("check_slots") or None):
        try:
            if v is not None and int(v) > 0:
                return int(v)
        except (TypeError, ValueError):
            continue
    n, mb = (os.cpu_count() or 4) // 4, total_mb()
    return max(1, n if mb is None else min(n, round(mb / 1024) // 12))


QUICK = 60  # seconds: a command whose last run took less may use a quick slot
LENGTHS = 300  # commands remembered per checkout, the newest


def length_key(common, key):
    """(the store's record for this checkout's run lengths, this command's name in it), or None outside a git repo. The
    path of the worktree is no part of the command: each task has its own."""
    if not common:
        return None
    line = key["line"].replace(key["top"], ".") if key.get("top") else key["line"]
    name = lambda text: hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"run-lengths/{name(os.path.realpath(common))}", name(f"{key.get('at')}\0{line}")


def known_short(where):
    """Whether the last run of this command took under QUICK seconds. False when that is not known."""
    import tempo_state
    try:
        seconds = (tempo_state.record("claims", where[0]) or {}).get(where[1]) if where else None
        return bool(seconds) and seconds[0] < QUICK
    except (tempo_state.StoreError, TypeError, IndexError):
        return False


def remember_length(where, code, seconds):
    """Keep how long this command took. A quick failure says nothing about a run that passes, so it is left out."""
    import tempo_state
    if not where or (code and seconds < QUICK):
        return

    def put(rec):
        rec[where[1]] = [round(seconds, 1), round(time.time())]
        for old in sorted(rec, key=lambda k: rec[k][1])[:-LENGTHS]:
            del rec[old]
    with contextlib.suppress(tempo_state.StoreError, TypeError, IndexError):  # a length never fails a run
        tempo_state.change_record("claims", where[0], put)


ROOM = {"max_load": 1.0, "min_free_mb": 0, "wait_minutes": 20}  # defaults.yaml limits.heavy_*: the same values
ROOM_KEYS = {"max_load": ("heavy_max_load", "TEMPO_HEAVY_MAX_LOAD"),
             "min_free_mb": ("heavy_min_free_mb", "TEMPO_HEAVY_MIN_FREE_MB"),
             "wait_minutes": ("heavy_load_wait_minutes", "TEMPO_HEAVY_LOAD_WAIT_MINUTES")}
NICE = 10  # defaults.yaml limits.heavy_nice: the same value
POLL = 5  # seconds between load checks
SETTLE = 45  # seconds of a command that had to wait during which no other waiter passes: the 1-minute load lags


def room_settings(limits=None, env=None):
    """When a heavy run or a check waits for the machine: the env first, then the config's limits, then ROOM."""
    env = os.environ if env is None else env
    out = dict(ROOM)
    for k, (key, var) in ROOM_KEYS.items():
        for v in ((env.get(var) or None), (limits or {}).get(key)):
            if v is None:
                continue
            try:
                out[k] = max(0.0, float(v)); break
            except (TypeError, ValueError):
                continue  # a bad env value falls back to the config
    return out


def load1():
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):  # Windows has no load average
        return None


def cpus():
    return os.cpu_count() or 1


def free_mb():
    """Memory a new process can get without swapping, in MB, or None where it cannot be read."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) // 1024
        elif tempo_os.WINDOWS:
            mem = tempo_os.memory()
            return mem[1] if mem else None
        elif sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=5).stdout
            page = int(re.search(r"page size of (\d+) bytes", out).group(1))
            pages = dict(re.findall(r"^Pages ([a-z ]+):\s+(\d+)\.", out, re.M))
            return sum(int(pages.get(k, 0)) for k in ("free", "inactive", "speculative")) * page // 2 ** 20
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        pass
    return None


def busy(room):
    """Why the machine has no room for one more run now, or None."""
    if room.get("max_load"):
        load, n = load1(), cpus()
        if load is not None and load / n > room["max_load"]:
            return f"load {load:.1f} / {n} CPUs"
    if room.get("min_free_mb"):
        free = free_mb()
        if free is not None and free < room["min_free_mb"]:
            return f"memory {free} MB free, under {int(room['min_free_mb'])}"
    return None


def take_slot(pool, slots, label, room, on_slot=None, on_room=None, clock=time.monotonic, sleep=time.sleep,
              quick=0):
    """Wait until a slot is free and the machine has room, holding neither while it waits. The slots are `slots` leases of
    `pool`, and `quick` more for a command known to be short.
    One waiter at a time looks at the machine (the lease `admit`), never one whose pool is full, so a check never holds
    up a heavy run. After room's wait_minutes with a free slot it starts anyway.
    Return (the slot, the `admit` lease to keep for SETTLE seconds or None, seconds waited for a slot, who held one
    then, seconds waited for room, why, capped)."""
    import tempo_state
    cap = room.get("wait_minutes", ROOM["wait_minutes"]) * 60
    gated = bool(room.get("max_load") or room.get("min_free_mb"))
    start, blocked, since, holder, why, gate = clock(), 0.0, None, None, None, None
    while True:
        if since is not None:
            blocked, since = blocked + clock() - since, None
        slot = None
        for name in [*range(slots), *(f"quick-{i}" for i in range(quick))]:
            held = tempo_state.lease(f"{pool}:{name}", wait=0, note=note_of(label))
            if held.__enter__():
                slot = held
                break
            held.__exit__(None, None, None)
        if slot is None:
            if gate:
                release(gate)
                gate = None
            if holder is None:
                holder = holder_of(f"{pool}:0")
            if on_slot:
                on_slot(holder)
            sleep(2)
            continue
        now = None
        if gated:
            if gate is None:
                held = tempo_state.lease("admit", wait=0, note=note_of(label))
                if held.__enter__():
                    gate = held
                else:
                    held.__exit__(None, None, None)
            try:  # the load check never fails the run
                now = busy(room) if gate else "another run is starting"
            except Exception:
                now = None
        capped = now is not None and blocked >= cap
        if now is None or capped:
            if gate and (capped or not blocked):
                release(gate)
                gate = None
            return slot, gate, clock() - start - blocked, holder, blocked, why, capped
        release(slot)
        why, since = now, clock()
        if on_room:
            on_room(why)
        sleep(max(0.0, min(POLL, cap - blocked)))  # never past the cap


def worker(run, opts, cmd):
    """Runs in its own session: takes the slot, runs the command, writes result.txt, then exit."""
    pool = opts.get("pool") or ("heavy" if opts.get("heavy") else None)
    if os.environ.get("TEMPO_SLOT"):  # run by a command that holds a slot: waiting for a second one could never end
        pool = None
    (run / "state").write_text("waiting for a slot" if pool else "running", encoding="utf-8")
    lock, gate, waited, holder, load_wait, why, capped = None, None, 0.0, None, 0.0, None, False
    named, named_holder, t0, unheld = None, None, time.monotonic(), None
    import tempo_state  # inside functions: it imports tempo_procs at the top

    def waits_for(what):
        return lambda who: (run / "state").write_text(f"waiting for {what}: {who}", encoding="utf-8")

    try:
        if opts.get("lock"):
            (run / "state").write_text(f"waiting for lock {opts['lock']}", encoding="utf-8")
            named, named_holder = take_lock(opts["lock"], opts["label"], waits_for(f"lock {opts['lock']}"))
        named_wait = time.monotonic() - t0
        if pool:
            (run / "state").write_text("waiting for a slot", encoding="utf-8")
            lock, gate, waited, holder, load_wait, why, capped = take_slot(
                pool, max(1, opts["slots"]), opts["label"], opts.get("room") or {"max_load": 0}, waits_for("a slot"),
                lambda w: (run / "state").write_text(f"waiting for {w}", encoding="utf-8"), quick=opts.get("quick") or 0)
    except tempo_state.StoreError as e:  # no run without the slot or name it needs
        named_wait, unheld = time.monotonic() - t0, f"CANNOT START: {e}"[:300]
    waited += named_wait
    watched, mark = bool(opts.get("task") and opts.get("clean") and opts.get("top")), ""
    if watched:  # the wait may have been long: the tree the command really starts on counts
        mark, now = stamp(opts["top"]), tree(opts["cwd"])
        if now != (opts["head"], True):
            watched = False
            if now[0]:
                opts["head"], opts["clean"] = now
        (run / "stamp").write_text(mark if watched else "", encoding="utf-8")
    if lock:
        tempo_os.lower_priority(opts.get("nice") or 0)  # the command inherits it
    (run / "state").write_text("running", encoding="utf-8")
    start = time.monotonic()
    log, code, job, began, cannot, proc = Path(opts["log"]), 0, None, time.time(), None, None
    try:
        with open(log, "w", encoding="utf-8") as out:
            args = tempo_os.command(cmd)
            try:
                if unheld:
                    cannot = unheld
                else:
                    proc = tempo_os.spawn(args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                          cwd=opts["cwd"], env={**os.environ, "TEMPO_SLOT": "1"} if lock else None)
            except OSError as e:  # no such program, or one Windows cannot start: a result, not a dead worker
                cannot = f"CANNOT START: {args[0]}: {e.strerror or e}"[:300]
            if cannot:
                out.write(f"tempo_run: {cannot}\n")
                code, proc = 127, None
            job = proc and tempo_os.hold_job(proc.pid)  # Windows: keeps the command's job reachable after the command exits
            # for the reaps: PID, the clock before the spawn, and (Windows) its exact creation ticks
            if proc:
                (run / "command").write_text(f"{proc.pid} {began} {tempo_os.start_ticks(proc) or ''}".rstrip(), encoding="utf-8")
            try:
                if gate and proc:  # keep the next waiter back while the load of this one builds up
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=min(SETTLE, opts["timeout"] or SETTLE))
                    release(gate)
                    gate = None
                left = opts["timeout"] and max(0, opts["timeout"] - (time.monotonic() - start))
                code = proc.wait(timeout=left) if proc else code
            except subprocess.TimeoutExpired:
                tempo_os.kill(proc.pid, group=True)
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    tempo_os.kill(proc.pid, force=True, group=True); proc.wait()
                out.write(f"\ntempo_run: killed after {opts['timeout']} s\n")
                code = 124
    finally:
        if gate:
            release(gate)
        if lock:
            release(lock)
        if named:
            release(named)
    took = time.monotonic() - start
    if tempo_os.WINDOWS and code > 255 and not code & 0xFF:
        code = -(code >> 8)  # Git Bash exits with signal n << 8 when a signal kills it
    if code < 0:
        code = 128 - code  # died from a signal: the code a shell reports
    if proc:
        remember_length(opts.get("length"), code, took)
    killed = code in (137, 143) and not (run / "stopped").exists()
    stopped, kept = ([], []) if cannot else reap_leftovers(run.name, proc, started=began, job=job, command=command_of(run))
    tempo_os.close_job(job)
    if watched:
        now = tree(opts["cwd"])
        if now[0] and now != (opts["head"], True):
            opts["clean"] = False
        elif now[0] and mark and stamp(opts["top"]) == mark:
            (run / "steady").touch()  # a proof of this commit: `twin` may reuse it

    fails, total, tail = summary(log, opts["tail"])
    rows = [f"RUN: {opts['label']}  EXIT: {code}  TIME: {clock(took)}  WAITED: {clock(waited + load_wait)}  LOG: {log.as_posix()}",
            tree_line(opts)]
    if killed:
        rows.insert(0, killed_line(code - 128))
    rows += [cannot] if cannot else []
    rows += opts.get("before") or []
    reasons = [x for x, t in ((named_holder, named_wait), (holder, waited - named_wait)) if x and t >= 1]
    if load_wait >= 1 and why:
        cap = (opts.get("room") or {}).get("wait_minutes", ROOM["wait_minutes"]) * 60
        reasons.append(why + (f", started at the {clock(cap)} cap" if capped else ""))
    if reasons:
        rows.append("WAITED FOR: " + "; ".join(reasons))
    # on exit 0 the failure patterns are noise (a test named "failed", a logged Exception) and mislead agents
    if code and fails:
        rows.append(f"FAILURES: {len(fails)}" + (f" of {total} (see the log for the rest)" if total > len(fails) else ""))
        rows += fails
    elif code:
        rows.append("FAILURES: NIL")
    if stopped:
        rows.append(f"LEFTOVERS: stopped {len(stopped)} the command left running: " + "; ".join(stopped)[:400])
    if kept:
        rows.append(f"KEPT: {len(kept)} build daemon(s) until the task's teardown")
    rows.append("TAIL:")
    rows += tail
    tmp = run / "result.tmp"
    tmp.write_text("\n".join(rows) + "\n", encoding="utf-8")
    (run / "code").write_text(str(code), encoding="utf-8")
    run_end(run, opts, code, took, waited + load_wait, killed, len(stopped), load_wait)
    tempo_os.replace(tmp, run / "result.txt")  # last: its presence means the run is over


def command_of(run):
    """(pid, creation ticks as the process table gives them) of the command the worker started, as it wrote them
    down; the clock before the spawn stands in when the creation time could not be read. None before that."""
    try:
        f = (Path(run) / "command").read_text(encoding="utf-8").split()
        return int(f[0]), f[2] if len(f) > 2 else str(tempo_procs.win_ticks(float(f[1])))
    except (OSError, ValueError, IndexError):
        return None


def reap_leftovers(run_id, proc, worker=None, started=None, job=None, command=None):
    """Stop what the command left running: processes marked with this run, or in its process group.
    Windows has neither: there it is what descends from the command `proc` or, when the worker died, from the
    `worker` PID (each started at `started`, epoch seconds) and from the `command` the worker wrote down
    (command_of: pid, creation ticks), their orphans included (tempo_procs.win_targets), and whatever is still in the command's `job`."""
    try:
        table = tempo_procs.snapshot()
        mine = tempo_procs.protected(table)
        if tempo_os.WINDOWS:
            cmd_pid, cmd_start = command or (None, None)
            starts = [(pid, str(tempo_procs.win_ticks(started)) if started else None)
                      for pid in (proc.pid if proc is not None else None, worker) if pid and pid != cmd_pid]
            rows = [{"label": "run", "pid": pid, "start": at} for pid, at in starts + [(cmd_pid, cmd_start)] if pid and at]
            found = set(tempo_procs.win_targets(table, rows, mine)) | set(tempo_os.job_pids(job))
            hits = [p for p in table.values() if p["pid"] in found and p["pid"] not in mine]
        else:
            group = proc.pid if proc is not None else None
            hits = [p for p in table.values() if p["pid"] not in mine and
                    (tempo_procs.marks(p)["run"] == run_id or (group and group == p["pgid"]))]
        kept = [p for p in hits if KEEP_DAEMONS.search(p["command"])]
        gone = [p for p in hits if p not in kept]
        tempo_procs.kill_all([p["pid"] for p in gone], grace=5)
        return [f"{p['command'][:60]} ({tempo_procs.mb(p['rss_kb'])})" for p in gone], kept
    except Exception as e:  # cleanup never fails the run
        return [f"cleanup error: {e}"], []


def twin(task, key, head, repeats):
    """(this task's newest run of the same command on the same clean commit, whether it still goes), or None when it
    has to run. repeats: "" not reusable, "tree" in this worktree only, "commit" in any worktree of the repo."""
    import tempo_state  # inside functions: it imports tempo_procs at the top
    try:
        history = tempo_state.events(task)
    except tempo_state.StoreError:
        return None
    for e in reversed(history):
        if e.get("ev") != "run" or not e.get("dir"):
            continue
        run = Path(e["dir"])
        try:
            o = json.loads((run / "opts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):  # the OS cleaned the folder up
            continue
        was = o.get("key") or {}
        if o.get("head") != head or not o.get("clean") or {**was, "top": ""} != {**key, "top": ""}:
            continue
        here = was["top"] == key["top"]
        # asked before the result: a run that ends in between has its result by then, and is not run again
        going = alive(o.get("pid")) and not (run / "stopped").exists()
        if (run / "result.txt").exists():
            if not here and repeats != "commit":
                continue
            try:
                passed = (run / "code").read_text(encoding="utf-8").strip() == "0"
            except OSError:
                passed = False
            return (run, False) if repeats and passed and not o.get("before") and (run / "steady").exists() else None
        if here:
            # under a slot, a run not yet started may be queued for the very slot this one's parent holds
            if os.environ.get("TEMPO_SLOT") and not (run / "command").exists():
                return None
            with contextlib.suppress(FileNotFoundError):  # not written yet: the command has not started
                if (run / "stamp").read_text(encoding="utf-8") != stamp(key["top"]):
                    return None
            return (run, True) if going else None
    return None


def repeats(cmd, cfg):
    """How far a pass of this command holds on its commit: "commit" for tests, "tree" for typecheck and lint, else ""."""
    import tempo_affected as ta  # inside functions: only a task's run needs it
    line, commands = ta.bare(cmd), cfg.get("commands") or {}
    if re.search(r"[|<>`\n]|\$\(|\btempo_\w+\.py\b", line):  # it may write or read something else, or is a TEMPO script
        return ""
    try:
        steps = ta.steps(line)
    except ValueError:
        return ""

    def fits(template):
        t = ta.bare(template or "")
        if not t:
            return False
        rx = "".join(r".+" if i % 2 else re.escape(x) for i, x in enumerate(re.split(r"(\{\w+\})", t)))
        try:
            return bool(re.fullmatch(rx, line)) and len(ta.steps(t)) == len(steps)
        except ValueError:
            return False

    def any_of(*names):
        return any(fits(commands.get(n)) for n in names)

    if any_of("build", "build_scoped") or any(fits(t.get(k)) for t in cfg.get("targets") or [] for k in ("command", "scoped_command")):
        return ""
    if steps and all(ta.runner(words)[1] is not None for words, _ in steps):
        return "commit"
    if any_of("typecheck", "typecheck_scoped", "lint", "lint_scoped"):
        return "tree"
    return "commit" if any_of("test", "test_one", "test_local", "test_related") else ""


def wait(run, max_seconds, running=75):
    """Block up to max_seconds (0: no limit). Print the summary, or a RUNNING line and return `running`: 75 from the
    call that started the run, so `<run> -- tests && next` never goes on without a result; 0 from `wait`."""
    run = Path(run)
    if not (run / "opts.json").exists():
        print(f"tempo_run: no run at {run}", file=sys.stderr); return 2
    opts = json.loads((run / "opts.json").read_text(encoding="utf-8"))
    end = time.monotonic() + max_seconds if max_seconds else None
    while not (run / "result.txt").exists():
        if end is not None and time.monotonic() >= end:
            # not while `stop` is at work: it writes its own STOPPED summary
            if not alive(opts.get("pid")) and not (run / "result.txt").exists() and not (run / "stopped").exists():
                print(f"tempo_run: the worker for {opts['label']} died; see {opts['log']}", file=sys.stderr)
                # the command may outlive its worker, and the caller runs it again
                stopped, _ = reap_leftovers(run.name, None, worker=opts.get("pid"), started=opts["started"], command=command_of(run))
                (run / "code").write_text("1", encoding="utf-8")
                run_end(run, opts, 1, time.time() - opts["started"], killed=True, leftovers=len(stopped))
                # written down, so the next wait prints the same and the event is logged once
                (run / "result.txt").write_text(f"{killed_line('unknown')}\nRUN: {opts['label']}  EXIT: 1  WORKER DIED  LOG: {opts['log']}\n{tree_line(opts)}\n", encoding="utf-8")
                continue
            state = (run / "state").read_text(encoding="utf-8") if (run / "state").exists() else "starting"
            print(f"RUNNING{'' if running else ' (no result yet)'}: {opts['label']}  ID: {Path(run).as_posix()}  ELAPSED: {clock(time.time() - opts['started'])}  STATE: {state}"
                  + (quiet(run, opts["log"]) if state == "running" else ""))
            return running
        time.sleep(1)
    print((run / "result.txt").read_text(encoding="utf-8"), end="")
    return int((run / "code").read_text(encoding="utf-8"))


QUIET_MINUTES = 8  # a running command whose log has not grown this long may have hung


def quiet(run, log):
    """`  LOG QUIET: <m:ss>  LAST: <line>` when the log has not grown for QUIET_MINUTES, else "". Advisory: nothing
    is stopped. Its size is noted in the run folder at each look, since Windows may update a file's mtime late."""
    try:
        st, note = os.stat(log), Path(run) / "log-size"
        size, seen = note.read_text(encoding="utf-8").split() if note.exists() else (None, st.st_mtime)
        if str(st.st_size) != size:  # grew since the last look (the first look trusts the mtime)
            seen = st.st_mtime if size is None else time.time()
            note.write_text(f"{st.st_size} {seen}", encoding="utf-8")
        idle = time.time() - max(st.st_mtime, float(seen))
        if idle < QUIET_MINUTES * 60:
            return ""
        with open(log, "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - 65536))
            lines = [clean(x) for x in f.read().decode("utf-8", "replace").splitlines()]
    except (OSError, ValueError):
        return ""
    last = next((x.strip() for x in reversed(lines) if x.strip()), "")
    return f"  LOG QUIET: {clock(idle)}" + (f"  LAST: {last[:200]}" if last else "")


def stop(run):
    """Cancel one run: its worker and what it started. `wait` then prints the STOPPED summary."""
    run = Path(run)
    if not (run / "opts.json").exists():
        print(f"tempo_run: no run at {run}", file=sys.stderr); return 2
    opts = json.loads((run / "opts.json").read_text(encoding="utf-8"))
    if (run / "result.txt").exists():
        print(f"ENDED: {opts['label']} had already ended"); return 0
    (run / "stopped").touch()  # a worker that sees its command die first must not report an outside kill
    table = tempo_procs.snapshot()
    mine = tempo_procs.protected(table)
    # The worker is known by its own command line (a reused PID never matches). The command runs in its own
    # process group under the worker; the mark alone misses system binaries, whose environment macOS hides.
    # by folder name: the same run is /var/... to one caller and /private/var/... to another
    worker = [p["pid"] for p in table.values() if "--worker" in p["command"] and run.name in p["command"]]
    groups = {p["pgid"] for p in table.values() if p["ppid"] in worker}
    pids = [p["pid"] for p in table.values() if p["pid"] not in mine and
            (p["pid"] in worker or p["pgid"] in groups or tempo_procs.marks(p)["run"] == run.name)]
    if tempo_os.WINDOWS:  # no process groups: the worker's whole tree, and the orphans of what in it exited
        rows = [{"label": "run", "pid": w, "start": table[w]["start"]} for w in worker]
        pid, at = command_of(run) or (None, None)  # the command, when it exited before its children
        rows += [{"label": "run", "pid": pid, "start": at}] if pid else []
        pids += [p for p in tempo_procs.win_targets(table, rows, mine) if p not in pids]
    left = tempo_procs.kill_all(pids, grace=5)
    if not (run / "result.txt").exists():  # the worker died before it wrote a summary
        (run / "code").write_text("130", encoding="utf-8")
        (run / "result.txt").write_text(f"RUN: {opts['label']}  EXIT: 130  STOPPED by tempo_run.py stop  LOG: {opts['log']}\n{tree_line(opts)}\n", encoding="utf-8")
        run_end(run, opts, 130, time.time() - opts["started"])
    print(f"STOPPED: {opts['label']}  PROCESSES: {len(pids) - len(left)}" + (f"  STILL ALIVE: {left}" if left else ""))
    return 1 if left else 0


def status(task):
    """Each run the task's events.jsonl names: the RUNNING line, or the RUN and TREE lines of its summary."""
    import tempo_state  # inside functions: it imports tempo_procs at the top
    try:
        history = tempo_state.events(task)
    except tempo_state.StoreError as e:
        sys.exit(f"tempo_run: {e}")
    runs = [Path(e["dir"]) for e in history if e.get("ev") == "run" and e.get("dir")]
    runs = [r for r in runs if (r / "opts.json").exists()]  # the OS may have cleaned old run folders
    for run in runs:
        if (run / "result.txt").exists():
            print("\n".join(x for x in (run / "result.txt").read_text(encoding="utf-8").splitlines()
                            if x.startswith(("RUN:", "TREE:", "KILLED:"))))
        elif not (o := json.loads((run / "opts.json").read_text(encoding="utf-8"))).get("pid"):
            print(f"RUNNING: {o['label']}  ID: {run.as_posix()}  STATE: starting")  # no worker yet: never call it dead
        else:
            wait(run, 0.01)  # prints RUNNING, or reports a dead worker once
    if not runs:
        print("RUNS: NIL")
    return 0


def alive(pid):
    return tempo_os.alive(pid)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    task = None
    while argv[:1] == ["--task"] and len(argv) > 1:  # `<run>` carries one already (0.11.1): a second is no command
        task, argv = argv[1], argv[2:]
    if argv[:1] == ["--worker"]:
        run = Path(argv[1])
        opts = json.loads((run / "opts.json").read_text(encoding="utf-8"))
        worker(run, opts, opts["cmd"])
        return 0
    if argv[:1] == ["wait"]:
        p = argparse.ArgumentParser(prog="tempo_run.py wait")
        p.add_argument("id")
        p.add_argument("--max", type=int, default=110)
        a = p.parse_args(argv[1:])
        return wait(a.id, a.max, running=0)
    if argv[:1] == ["stop"] and len(argv) == 2:
        return stop(argv[1])
    if argv == ["status"] and task:
        return status(task)
    p = argparse.ArgumentParser(prog="tempo_run.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--heavy", action="store_true", help="queue for a heavy slot")
    p.add_argument("--task", help="the task folder, .tempo/<task-id>")
    p.add_argument("--in", dest="where", help="run the command in this folder (default: the current one)")
    p.add_argument("--slots", type=int, help="heavy slots (default: env TEMPO_HEAVY_SLOTS, limits.heavy_slots, CPUs / 6)")
    p.add_argument("--lock", help="hold this machine-wide lock for the whole run (runs that share one install folder)")
    p.add_argument("--label", help="a few words naming the run (default: the command)")
    p.add_argument("--log-dir", help="folder for the log (default: a new private temp folder)")
    p.add_argument("--tail", type=int, default=25)
    p.add_argument("--timeout", type=int, help=f"seconds before the command is killed (exit 124); default {DEFAULT_TIMEOUT}")
    p.add_argument("--max", type=int, default=110, help="seconds this call blocks; 0: until the run ends")
    p.add_argument("--again", action="store_true", help="start a new run even when the same one goes on or passed on this commit")
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args(argv)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        p.print_usage(sys.stderr); return 2
    task = task or a.task
    where = os.path.abspath(a.where or os.getcwd())
    if not os.path.isdir(where):
        print(f"tempo_run: --in {a.where}: no such folder", file=sys.stderr); return 2
    if task and not a.where and (mine := wrong_tree(task, where)):
        print(f"WRONG TREE: {Path(git_dirs(where)[0]).as_posix()} is the main checkout, and this task has worktrees "
              f"({', '.join(mine)}). A run here tests the checkout's HEAD, not the task's; nothing ran. Add "
              f"--in <the worktree> (--in <the main checkout> to run here on purpose).")
        return 2
    steps, limits, env, wt_env, config = [], {}, {}, {}, {}
    if task:
        try:
            cfg = json.loads(tempo_procs.cfg(Path(task).resolve().parent.parent, "resolve", "--format", "json"))
            config = cfg["config"]
            steps = (cfg["config"].get("worktree") or {}).get("before_run") or []
            limits = cfg["config"].get("limits") or {}
            env = cfg["config"].get("env") or {}
            wt_env = {**env, **((cfg["config"].get("worktree") or {}).get("env") or {})}
        except Exception as e:  # no config, or tempo_config.py cannot run here
            why = (getattr(e, "stderr", None) or str(e) or type(e).__name__).strip().splitlines() or [type(e).__name__]
            print(f"CONFIG: not resolved, so env, worktree.before_run and limits are skipped: {why[-1][:200]}")
    pool = decide_pool(cmd, a.heavy, config, where)
    heavy = pool == "heavy"
    head, tidy = tree(where)
    top, _, common = git_dirs(where) if head else (None, None, None)
    line = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
    pre = env_prefix(env)  # a line from `tempo_config.py cmd` starts with it
    key = {"line": line[len(pre):] if pre and line.startswith(pre) else line, "env": pre, "around": surroundings(os.environ, env), "repo": common, "top": top,
           "at": os.path.relpath(os.path.realpath(where), os.path.realpath(top)) if top else None}
    if task and tidy and not a.again:
        found = twin(task, key, head, repeats(key["line"], config))
        if found and found[1]:
            print(f"JOINED: {a.label or key['line'][:80]}  ID: {found[0].as_posix()}", flush=True)
            return wait(found[0], a.max)
        if found:
            ended = time.strftime("%Y-%m-%d %H:%M", time.localtime((found[0] / "result.txt").stat().st_mtime))
            print(f"REUSED: {found[0].as_posix()}  ENDED: {ended}")
            return wait(found[0], a.max)
    length = length_key(common, key) if heavy else None
    quick = int(limits.get("quick_slots", 1) or 0) if known_short(length) else 0
    slots = check_slots(limits) if pool == "check" else a.slots or default_slots(limits)
    # a hung run ends on its own; the default clears a whole suite or package folder several times over under load
    a.timeout = a.timeout or DEFAULT_TIMEOUT
    label = a.label or " ".join(cmd)[:80]
    run = Path(tempfile.mkdtemp(prefix="tempo-run-"))
    log_dir = Path(a.log_dir) if a.log_dir else run
    log_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", label).strip("-")[:40] or "run"
    log = log_dir.resolve() / f"{time.strftime('%H%M%S')}-{slug}.log"
    before = before_run(steps, where, env_prefix(wt_env))  # first, so TREE sees the tree the command runs on
    if steps:
        head, tidy = tree(where)
    lock = re.sub(r"[^A-Za-z0-9_.-]+", "-", a.lock).strip("-.") if a.lock else None
    opts = {"label": label, "log": log.as_posix(), "heavy": heavy, "pool": pool, "lock": lock, "slots": slots, "quick": quick, "length": length, "tail": a.tail,
            "timeout": a.timeout, "room": room_settings(limits), "nice": limits.get("heavy_nice", NICE), "cmd": with_env(cmd, env, tool_dirs(where, top)),
            "cwd": where, "started": time.time(), "task": os.path.abspath(task) if task else None, "head": head,
            "clean": tidy, "top": top, "before": before, "key": key}
    (run / "opts.json").write_text(json.dumps(opts), encoding="utf-8")
    owner = tempo_procs.find_owner()
    if task:
        import tempo_state  # inside functions: it imports tempo_procs at the top
        try:
            tempo_procs.register(task, owner)
        except tempo_state.StoreError:  # the run is wanted all the same, as when its event cannot be added
            pass
        tempo_procs.event(task, ev="run", id=run.name, dir=str(run), label=label, heavy=heavy, pool=pool, quick=bool(quick))
    env = tempo_procs.task_env(task, owner, run=run.name)
    w = tempo_os.spawn([sys.executable, os.path.abspath(__file__), "--worker", str(run)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, env=env,
                       stderr=open(run / "worker.err", "w", encoding="utf-8"))
    # reaped as soon as it ends: a killed worker left as a zombie would still be seen as the holder of its leases
    threading.Thread(target=w.wait, daemon=True).start()
    opts["pid"] = w.pid
    (run / "opts.json").write_text(json.dumps(opts), encoding="utf-8")
    return wait(run, a.max)


if __name__ == "__main__":
    sys.exit(main())
