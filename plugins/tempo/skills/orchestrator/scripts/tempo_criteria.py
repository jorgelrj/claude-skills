#!/usr/bin/env python3
"""TEMPO criteria: check the acceptance criteria a command can prove, and write the QA report, with no agent.

  tempo_criteria.py <task dir> --repo R --worktree W --head H --out qa-r<N>.md

It reads the criteria of spec.md or repro.md and of the Work Orders. For a tag in several, the line with a `Check:` wins; in the
fast lane the Work Order's always does. One dropped from scope (`[AC-n] DROPPED (esc-N.md, ...)`, answered) is left out:
  Live: NONE (<class>: ...)   runs its `Test:` command, or the Work Order §5 command that runs the test it names
  Live: CLI, Live: API        runs the one command the criterion gives, `Check: <command> · Expect: <what it shows>`
Expect is a list, with commas or `and`, of an exit code (exit 2), an HTTP status (201; API only and always there; the
command then prints the response head, `curl -sS -i`) and texts in backticks or quotes the output must hold. Quoted, a whole
`exit 2` is still the exit code, and for API a whole `201` or `HTTP 201` the status. Any other word
(a `not`, a text outside quotes) is something the script cannot check. A command must exit 0 unless Expect names another code.
For API it starts the config's api surface whose `url` (or `health` address) the command calls, and what that needs, through tempo_procs.py, and
stops it after; it leaves to the QA agent an address that answers already, a surface with neither `url` nor `health`, and a
docker stack or an emulator.
A test (a `Check:` that runs one too) passes when its runner exits 0, counts a passed test and skipped none. A test given by name must stand under exactly
that name in a test file its command runs; so must the name a command filters by, since runners match a part of a name.
Every command runs in W, at the clean commit H, through tempo_run.py: a test that passed on that commit is not run again.
A failure is run a second time. Each output is saved as qa/AC-n.txt (API: qa/AC-n.http.txt); from round 2 on, the evidence of
the round before moves to qa/r<N-1>/ first.
What it cannot run is BLOCKED, never PASS, and stays for the QA agent, which writes over those lines in the same report: a
screen, a `Design:` line, a `Setup:`, a live criterion with no `Check:`, a test that names no command, a run that tested
nothing. The Done-when steps are filled from the map in §1 of spec.md or §2 of the first Work Order: a step is done by its
criteria, or by a later stage when its entry starts with Ship, PR, CI or Docs. Prints
  AC-n: PASS|FAIL|BLOCKED | <why>
  QA: <file>  RESULT: PASS|FAIL  CHECK: PASS|FAIL       CHECK is the document checker's; its findings come before
  LEFT: AC-n, AC-m                                      only when the QA agent has these to do
Exit 0 PASS, 1 a criterion or step failed, 3 nothing failed and some are LEFT, 2 a usage error, a worktree that is not
clean at H, or a report the checker refuses. Standard library only, plus git.
"""
import argparse
import json
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "document-standard" / "scripts"))
import check_doc  # noqa: E402

sys.path.insert(0, str(HERE))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_affected as ta  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

CLASSES = "cosmetic|additive|refactor|config|guard|docs|bar|race|external|fault"
PART = r"(?=\s+(?:Test|Live|Design|Cost|Check):|\s*·\s*(?:Setup|Do|Check|Expect|Evidence):|\s*$)"
NO_TEST = re.compile(r"\bRan 0 tests\b|\bno tests? (?:to run|ran|found|were found|collected|files)\b|\bcollected 0 items\b|\b0 (?:passing|tests)\b", re.I)
# What the summaries of the common runners count (one group per form). A total that holds the skipped ones too is fine: a
# skipped test already stops the pass.
PASSED = re.compile(r"\b(\d+) (?:tests? )?pass(?:ed|ing)?\b|\bPassed: +(\d+)|[#\u2139] pass (\d+)|\+(\d+)(?: ~\d+)?: All tests passed|\bRan (\d+) tests?\b"
                    r"|\bTests run: (\d+)|\bOK \((\d+) tests?\b|^Tests: (\d+), Assertions|\b(\d+) examples?, |\b(\d+) runs, |\bExecuted (\d+) tests?\b")
SKIPPED = re.compile(r"\b(\d+) (?:tests? )?(?:skip(?:ped|s)?|pending|ignored|todo|xfailed|xpassed)\b|\b(?:skipped|expected failures)=(\d+)|\bSkipped: +(\d+)"
                     r"|[#\u2139] (?:skipped|todo) (\d+)|\+\d+ ~(\d+)")
GROUPS = re.compile(r"\s*(?:Test Suites|Test Files|Snapshots)\b")  # jest and vitest count files here, not tests
LATER = re.compile(r"(?:ship|PR|pull request|CI|docs)\s*(?:$|[:(,])", re.I)  # the stages after QA that do a Done-when step
CONNECTIVE = re.compile(r"(?i)\b(?:and|with|the|a|output|body|response|holds?|contains?|prints?|shows?|HTTP|status)\b|[\s,.;:]")
CARGO_VALUE = re.compile(r"(?:-p|-j|-F|--(?:package|exclude|jobs|features|target|target-dir|manifest-path|profile|test|bin|bench|test-threads|color|format|message-format))$")
KEPT = 200_000  # characters of an output an evidence file keeps
SHARED = re.compile(r"\bdocker\b|\bpodman\b|\bemulator\b|\bsimctl\b|\badb\b")


class Fail(Exception):
    pass


class Blocked(Exception):
    """This script cannot check the criterion."""


# ---------- the criteria ----------

def read(p):
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""


def orders(d):
    return sorted(p for p in d.glob("wo-*.md") if re.fullmatch(r"wo-\d+\.md", p.name))


def criteria(d):
    """{tag: its text on one line}, in the order the documents define them."""
    out, fast, gone = {}, (tempo_state.read(d) or {}).get("fast"), tempo_state.dropped(d)
    for p in (d / "spec.md", d / "repro.md", *orders(d)):
        tag, found = None, {}
        for line in read(p).splitlines():
            m = check_doc.AC_DEF_RE.match(line)
            if m:
                tag = m[1]
                found[tag] = line
            elif tag and line.startswith((" ", "\t")):
                found[tag] += " " + line.strip()
            else:
                tag = None
        for t, text in found.items():
            if t not in gone and (t not in out or fast or ("Check:" in text and "Check:" not in out[t])):
                out[t] = text
    return out


def part(text, name):
    m = re.search(rf"(?:^|[\s·]){name}:\s*(.*?){PART}", text)
    return m[1].strip().rstrip(".").strip() if m else ""


def command_in(value):
    """The command a part holds: what is in backticks, else all of it."""
    m = re.search(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", value)
    return m[2].strip() if m else value


def check_line(text):
    """(command, expected) of `Check: <command> · Expect: <what it shows>`."""
    m = re.search(r"\bCheck:\s*(?:(`+)(.+?)\1|(.+?))\s*·\s*Expect:\s*(.*?)(?=\s*·\s*Evidence:|\s+(?:Design|Cost):|\s*$)", text)
    if not m:
        return None, ""
    if (m[1] or "`") in (m[2] or m[3]):
        raise Blocked("its Check is not one command in backticks")
    return (m[2] or m[3]).strip(), m[4].strip()


def expected(words, api=False):
    """(exit code, HTTP status or None, [texts]) of an Expect. Blocked when it says anything else."""
    words = re.sub(r"([`\"])(exit(?: code)?\s+\d+" + (r"|(?:HTTP\s+)?[1-5]\d\d" if api else "") + r")\1", r" \2 ", words)
    spans = [a or b for a, b in re.findall(r"`([^`]+)`|\"([^\"]+)\"", words)]
    rest = re.sub(r"`[^`]+`|\"[^\"]+\"", " ", words)
    code = re.search(r"\bexit(?: code)?\s+(\d+)\b", rest)
    rest = rest.replace(code[0], " ", 1) if code else rest
    status = re.search(r"(?<![\w.])([1-5]\d\d)(?![\w.]\w)", rest)
    rest = rest[:status.start()] + " " + rest[status.end():] if status else rest
    if left := CONNECTIVE.sub(" ", rest).split():
        raise Blocked(f"its Expect says something it cannot check (`{flat(' '.join(left))[:60]}`): only an exit code, a status and texts in backticks")
    if not (spans or code or status):
        raise Blocked("its Expect names no exit code, status or text in backticks")
    return int(code[1]) if code else 0, status[1] if status else None, spans


def tally(out):
    """(tests that passed or None when the output counts none, tests skipped, those of them a jest or vitest name filter left out)."""
    passed, skipped, others = None, 0, 0
    for line in re.sub(r"\x1b\[[0-9;]*m", "", out).splitlines():
        if GROUPS.match(line):
            continue
        done = [int(next(x for x in m.groups() if x)) for m in PASSED.finditer(line)]
        done += [1] if re.match(r"\s*--- PASS:", line) else []
        gone = sum(int(next(x for x in m.groups() if x)) for m in SKIPPED.finditer(line)) + bool(re.match(r"\s*--- SKIP:", line))
        if done:
            passed = (passed or 0) + sum(done)
        skipped += gone
        others += gone if re.match(r"\s*Tests:?\s+\d.*(?:\btotal$|\(\d+\)$)", line.rstrip()) else 0
    return passed, skipped, others


def defines(text, name):
    """Whether a test file's text holds a test, or a class of tests, with exactly this name or title."""
    n = re.escape(name)
    forms = [rf"(?:test|it|specify|scenario|testWidgets|testGoldens|blocTest(?:<[^>\n]*>)?)(?:\.only)?\s*\(\s*(['\"`]){n}\1", rf"(?:it|test|specify|scenario)\s+(['\"]){n}\1",
             rf"@\w*Test\b[^{{}};]*?[\s`]{n}`?\s*\(", rf"#\[(?:\w+::)?test\b[^{{}};]*?\s{n}\s*\("]
    if re.match(r"test", name, re.I):
        forms += [rf"(?:async\s+)?(?:def|func)\s+{n}(?!\w)"]
    if re.search(r"Tests?|Spec", name):
        forms += [rf"(?:[\w@]+\s+)*class\s+{n}(?!\w)"]
    return any(re.search(r"(?m)^[ \t]*" + x, text) for x in forms)


def filters(cmd):
    """The test names a command's runner filters by. Paths and markers are none."""
    out = []
    for words, _ in ta.steps(cmd):
        line, rest = ta.runner(words)
        rest = line.split() if rest is not None and re.search(r"\bmvnw?\b|\bgradlew?\b", line) else rest or []  # these take the filter before the task too
        rest = [w.replace("\x01", " ") for w in rest]
        for w, value in zip(rest, [*rest[1:], ""]):
            flag, eq, given = w.partition("=")
            if ta.FILTER.match(w) and flag != "-m" and "Path" not in flag:
                out.append((given if eq else value).strip("^$"))
            elif re.search(r"\brspec\b", line) and re.match(r"-e.", w + " "):  # `-e name` or `-ename`
                out.append(w[2:] or value)
        if re.search(r"\bcargo\b.*\btest\b", line):  # cargo takes a part of a name as a plain word, before or after `--`
            out += [w for before, w in zip(["", *rest], rest) if not w.startswith("-") and not CARGO_VALUE.match(before)]
    return out


def answers(url):
    """Whether something listens at the address of a url."""
    at = urlsplit(url)
    if not at.hostname:
        raise Blocked(f"the config's url {url} holds no address")
    try:
        socket.create_connection((at.hostname, at.port or (443 if at.scheme == "https" else 80)), timeout=2).close()
        return True
    except OSError:
        return False


# ---------- running ----------

class Checks:
    def __init__(self, a, d):
        self.a, self.d, self.wt = a, d, Path(a.worktree).resolve()
        self.files = set(git(self.wt, "ls-files").splitlines())
        self.up, self.api, self.env, self.seed = None, None, [], None  # the api surface: None not tried, "" up, else why it is not

    def execute(self, cmd):
        """(exit code, output, `run <ID> TREE <sha>`)."""
        r = subprocess.run([sys.executable, str(HERE / "tempo_run.py"), "--task", str(self.d), "--in", str(self.wt), "--max", "0", "--", cmd],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        log, tree = re.search(r"^RUN: .*LOG: (.+)$", r.stdout, re.M), re.search(r"^TREE: (\S+) (clean|dirty)", r.stdout, re.M)
        if not log or not tree or r.stdout.startswith("KILLED:"):
            raise Blocked("the run was stopped or left no log")
        if tree[1] != self.a.head[:len(tree[1])]:
            raise Blocked(f"it ran at {tree[1]}, not at the head")
        return r.returncode, Path(log[1]).read_text(encoding="utf-8", errors="replace"), f"run {Path(log[1]).parent.name} TREE {tree[1]}"

    def test_command(self, value):
        """The command that runs a criterion's test."""
        cmd = command_in(value)
        try:
            words = [w for w in ta.steps(cmd)[0][0] if not re.match(r"\w+=", w)] if cmd else []
        except (ValueError, IndexError):
            words = []
        if len(words) > 1 and words[0] != "test" and (ta.runner(words)[1] is not None or "`" in value and (shutil.which(words[0]) or (self.wt / words[0]).is_file())):
            self.provable(cmd)
            return cmd
        name = re.sub(r"\s*\(.*$|\s+in\s+\S*[./]\S*$", "", cmd).strip("`\"' ")
        why = Blocked("it names no command, and no Work Order §5 command runs a test of exactly that name")
        for p in orders(self.d) if name else []:
            for _, kind, line in ta.order_lines(read(p)):
                if kind in ("RUN", "SLOW") and self.runs(line, name):
                    try:
                        self.provable(line)
                        return line
                    except Blocked as e:
                        why = e
        raise why

    def runs(self, line, name):
        """Whether a command runs the test of this name, or this whole test file."""
        at = lambda f, path: f == path or f.endswith("/" + path)  # noqa: E731
        module = lambda w: not re.fullmatch(r"\w+(?:\.\w+)+", w) or any(at(f, w) or at(f, w.replace(".", "/") + ".py") for f in self.files)  # noqa: E731
        whole = not ta.filtered(line) and ("unittest" not in line or all(module(w) for w in line.split()))  # test_a.Class picks one class
        tests = ta.tests_in(line, self.files)
        if any(at(f, name) for f in self.files):
            return whole and any(at(f, name) for f in tests)
        path, _, test = name.partition("::") if "::" in name else ("", "", name)
        *owners, test = [test] if " " in test else re.split(r"::|[./#]", test)
        owners = [x for x in owners if x[:1].isupper()]
        if path:
            tests = [f for f in tests if at(f, path)]
        said = whole or re.search(rf"(?<!\w){re.escape(test)}(?!\w)", line)
        texts = [read(self.wt / f) for f in tests] if test and said else []
        return any(defines(t, test) and all(re.search(rf"\bclass\s+{x}(?!\w)", t) for x in owners) for t in texts)

    def provable(self, cmd):
        """Raise Blocked when a test command cannot run, or a pass of it would not show that the test passed."""
        if why := ta.not_runnable(cmd, None, self.files):
            raise Blocked(f"its test command cannot run: {why}")
        lexer = shlex.shlex(re.sub(r"\d*>&\d+|&>>?", " ", ta.bare(cmd)), posix=True, punctuation_chars="&;|")
        lexer.whitespace_split, lexer.commenters = True, ""
        if any(set(w) <= set("&;|") and w != "&&" for w in lexer if w):
            raise Blocked("its test command joins commands with something other than &&, which can hide a failed test")
        if left_out := re.search(r"\s--?(?:deselect|ignore|exclude|skip|passWithNoTests)\S*", cmd):
            raise Blocked(f"its test command leaves tests out ({left_out[0].strip()})")
        for name in filters(cmd):
            last = name if " " in name else re.split(r"::|[./#]", name)[-1]
            files = ta.tests_in(cmd, self.files)
            if not files and last:  # it names no file: any test file that holds the name
                files = [f for f in git(self.wt, "grep", "-l", "-F", "-e", last, ok=(0, 1)).splitlines() if ta.is_test(f)]
            if not last or not any(defines(read(self.wt / f), last) for f in files):
                raise Blocked(f"no test of exactly the name `{flat(name)}` stands in the files its command runs")

    def surface(self, cmd):
        """Start what an API check calls, once. Raises Blocked when it cannot."""
        try:
            qa = json.loads(tempo_procs.cfg(self.a.repo, "qa")) or {}
            fill = lambda x: x.replace("{worktree}", re.sub(r"[^a-z0-9]+", "_", self.wt.name.lower()).strip("_"))  # noqa: E731  as worktree.setup fills it
            by = {s["name"]: s for s in qa.get("surfaces") or []}
            apis = [s for s in by.values() if s["kind"] == "api"]
            called = [s for s in apis if s.get("url") and re.search(re.escape(fill(s["url"]).rstrip("/")) + r"(?![\w.:-])", cmd)]
            origin = re.search(r"https?://[^\s/'\"]+", cmd)
            called = called or [s for s in apis if not s.get("url") and origin and origin[0] in fill(s.get("health") or "")]
            if len(called) != 1 or qa.get("live") is False:
                raise Blocked("the config offers no single api surface whose url or health address its command calls (qa.surfaces)")
            if self.up is None:
                self.api, self.up = called[0]["name"], "its service could not be started"
                self.up = self.start(qa, by, called[0], fill) or ""
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as e:
            raise Blocked(f"the config's qa surfaces cannot be read or started ({type(e).__name__})")
        if self.api != called[0]["name"]:
            raise Blocked(f"it calls surface {called[0]['name']}, and one run starts one api surface ({self.api})")
        if self.up:
            raise Blocked(self.up)

    def start(self, qa, by, api, fill):
        """Why the service is not up, or None."""
        chain, todo = [], [api]
        while todo:
            s = todo.pop()
            chain = [s, *(x for x in chain if x is not s)]
            todo += [by[n] for n in s.get("needs") or [] if n in by]
        if shared := next((s for s in chain if SHARED.search(s["start"])), None):
            return f"surface {shared['name']} is a stack or a device another task may share"
        if blind := next((s for s in chain if not (s.get("url") or s.get("health") or s is not api and s.get("ready"))), None):
            return f"surface {blind['name']} has neither url nor health in the config, so nothing shows whose answer it is"
        where = str(self.wt)

        def healthy(s):
            return subprocess.run(tempo_os.command([fill(s["health"])]), cwd=where, stdin=subprocess.DEVNULL, capture_output=True, timeout=30).returncode == 0

        def ready(s):
            return (not s.get("url") or answers(fill(s["url"]))) and (not s.get("health") or healthy(s))

        for s in chain:
            if s.get("url") and answers(fill(s["url"])) or s.get("health") and healthy(s):
                return f"something else already answers for surface {s['name']}"
        for s in chain:
            args = [x for k in ("ready", "stop") if s.get(k) for x in (f"--{k}", fill(s[k]))]
            r = subprocess.run([sys.executable, str(HERE / "tempo_procs.py"), "start", "--task", str(self.d), "--label", s["name"], "--cwd", where,
                                *args, "--", fill(s["start"])], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
            self.env.append((s["name"], fill(s["start"])))
            if r.returncode:
                return f"surface {s['name']} did not start: {((r.stdout + r.stderr).strip() or 'no output').splitlines()[0][:200]}"
            for left in range(60, 0, -1):
                if ready(s):
                    break
                if left == 1:
                    return f"surface {s['name']} does not answer at its url or health check"
                time.sleep(1)
        if qa.get("seed") and subprocess.run(tempo_os.command([fill(qa["seed"])]), cwd=where, stdin=subprocess.DEVNULL, capture_output=True).returncode:
            return "the seed command failed"
        self.seed = qa.get("seed")
        return None

    def stop(self):
        for name, _ in reversed(self.env):
            subprocess.run([sys.executable, str(HERE / "tempo_procs.py"), "stop", "--task", str(self.d), "--label", name], capture_output=True, stdin=subprocess.DEVNULL)

    # ---------- one criterion ----------

    def check(self, tag, text):
        """(PASS, FAIL or BLOCKED, the report line, why)."""
        live, method = part(text, "Live"), "LIVE-CLI"
        kind = re.match(rf"NONE\s*\(({CLASSES})\b", live)
        if kind:
            method = f"TEST ({kind[1]})"
        elif re.match(r"API\b", live):
            method = "LIVE-API"
        elif re.match(r"(WEB|ANDROID|IOS)\b", live):
            method = "LIVE-WEB" if live.startswith("WEB") else "LIVE-MOBILE"
        steps, counted = "none", bool(kind)
        try:
            if re.search(r"\sDesign:\s*(?!NIL\b)\S", text):
                raise Blocked("it is compared with a design frame")
            if method in ("LIVE-WEB", "LIVE-MOBILE"):
                raise Blocked("its surface is a screen")
            if not kind and not re.match(r"(API|CLI)\b", live):
                raise Blocked("its Live line names no surface and no class")
            if not re.fullmatch(r"(?i)(?:NIL|none)?", part(text, "Setup")):
                raise Blocked("its Setup is not done by a script")
            if kind:
                cmd, want = self.test_command(part(text, "Test")), (0, None, [])
            else:
                cmd, words = check_line(text)
                if not cmd or not words:
                    raise Blocked("it gives no `Check: <command> · Expect: <what it shows>`")
                want = expected(words, method == "LIVE-API")
                if method == "LIVE-API" and not want[1]:
                    raise Blocked("its Expect names no HTTP status")
                if method == "LIVE-CLI" and re.search(r"https?://|\blocalhost\b|\b127\.0\.0\.1\b", cmd):
                    raise Blocked("its Check calls an address, and only `Live: API` starts what answers there")
                if why := ta.not_runnable(cmd, None, self.files):
                    raise Blocked(f"its Check cannot run: {why}")
                if method == "LIVE-CLI" and self.is_test(cmd):
                    self.provable(cmd)
                    counted = True
            tick = "``" if "`" in cmd else "`"
            steps = f"{tick}{cmd}{tick} in the integrated tree"
            if method == "LIVE-API":
                self.surface(cmd)
            said, saved, run = self.once(cmd, want, counted)
            again = ""
            if said:
                second, more, run = self.once(cmd, want, counted)
                saved += "\n\n# second run\n" + more
                again = ". Reproduced: 2/2" if second else ". Reproduced: 1/2 INTERMITTENT"
        except Blocked as e:
            return "BLOCKED", f"- {tag}: BLOCKED. Method: {method}. Steps: {steps}. Observed: not checked by the script, {e}. Evidence: NIL. Supporting: NIL", str(e)
        name = f"qa/{tag}.{'http.txt' if method == 'LIVE-API' else 'txt'}"
        (self.d / name).write_text(f"$ {cmd}\n# {run}\n{saved}", encoding="utf-8")
        seen = said or ("the test passes" if kind else "; ".join([f"exit {want[0]}", *([f"HTTP {want[1]}"] if want[1] else []), *(f"the output holds `{flat(x)}`" for x in want[2])]))
        return ("FAIL" if said else "PASS",
                f"- {tag}: {'FAIL' if said else 'PASS'}. Method: {method}. Steps: {steps}. Observed: {seen}. Evidence: {name}, {run}. Supporting: NIL{again}", seen)

    def is_test(self, cmd):
        """Whether a command runs a test runner or test files."""
        return bool(ta.tests_in(cmd, self.files)) or any(ta.runner(words)[1] is not None for words, _ in ta.steps(cmd))

    def once(self, cmd, want, counted):
        """(what is wrong, or '', the output, the run) of one run. `counted`: it is a test run, which must show a passed test."""
        code, out, run = self.execute(cmd)
        if code in (124, 126, 127) and code != want[0]:
            raise Blocked(f"the command {'timed out' if code == 124 else 'cannot start here'} (exit {code}, {run})")
        kept = out if len(out) <= KEPT else out[:KEPT // 2] + "\n... cut ...\n" + out[-KEPT // 2:]
        if counted and not code:
            passed, skipped, others = tally(out)
            if NO_TEST.search(out) and not passed or passed == 0:
                raise Blocked(f"the command ran no test ({run})")
            if skipped > (others if ta.filtered(cmd) else 0):
                raise Blocked(f"the command skipped a test, which may be this one ({run})")
            if passed is None and (skipped or self.is_test(cmd)):
                raise Blocked(f"the output counts no passed test ({run})")
        wrong = [f"exit {code} in place of {want[0]}"] if code != want[0] else []
        if want[1]:
            heads = re.findall(r"^HTTP/\S+ (\d{3})", out, re.M)
            if not heads and not wrong:
                raise Blocked("its output shows no HTTP status: the command needs `curl -sS -i`")
            if heads and heads[-1] != want[1]:
                wrong.append(f"HTTP {heads[-1]} in place of {want[1]}")
        wrong += [f"the output does not hold `{flat(x)}`" for x in want[2] if x not in out]
        return "; ".join(wrong), kept, run


def flat(text):
    return " ".join(text.replace("`", "'").split())[:160]


# ---------- the report ----------

def git(repo, *args, ok=(0,)):
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode not in ok:
        raise Fail((r.stderr.strip() or "git failed").splitlines()[0])
    return r.stdout.strip()


def done_when(d, results):
    """The `- DW-n:` lines of §3, from the Done-when map. A step no criterion proves is FAIL (qa 4.2)."""
    steps = check_doc.task_steps(d) or {}
    first = next(iter(orders(d)), None)
    entries = {}
    for text in (tempo_state.section(read(d / "spec.md"), 1), tempo_state.section(read(first), 2) if first else ""):
        for line in text.splitlines():
            if m := re.match(r"\s*-\s*Done-when map:\s*(.*)$", line):
                entries = {k: v.strip(" ,;.") for k, v in check_doc.DW_MAP_ENTRY_RE.findall(m[1])} | entries
    out, gone = [], tempo_state.dropped(d)
    for dw, line in steps.items():
        by = [t for t in re.findall(r"AC-\d+", entries.get(dw, "")) if t not in gone]
        answer = re.search(r"NOT BUILT:.*\(Jorge,\s*([QD]-\d+|esc-\d+\.md)\)", line)
        if answer:
            out.append((dw, "NOT BUILT", f"Jorge's answer {answer[1]}", "the step is set aside, nothing was built for it"))
        elif by:
            left = [t for t in by if results.get(t) != "PASS"]
            state = "PASS" if not left else "FAIL" if any(results.get(t) == "FAIL" or t not in results for t in left) else "BLOCKED"
            out.append((dw, state, ", ".join(by), "its criteria pass" if not left else f"{', '.join(left)} not passed"))
        elif LATER.match(entries.get(dw, "")):
            out.append((dw, "STAGE", entries[dw].replace(". ", ", "), "a later stage does it"))
        else:
            out.append((dw, "FAIL", "NIL", "the Done-when map names no criterion and no later stage (Ship, PR, CI, Docs) for it"))
    return out


def regression(d, head):
    text = read(d / "integration.md")
    runs = re.findall(r"\bTREE ([0-9a-f]{7,40}) ", tempo_state.section(text, 4))
    said = re.match(r"[-*\s]*(PASS|FAIL)\b", tempo_state.section(text, 5))
    if not said:
        return "FAIL", f"- Integrate at {head[:12]}: no result in integration.md. NIL"
    return said[1], f"- Integrate at {runs[-1] if runs else head[:12]}: {said[1]}. NIL"


def set_aside(d, n):
    """From round 2 on: the evidence of the round before moves to qa/r<N-1>/, once."""
    old = d / "qa" / f"r{n - 1}"
    if n > 1 and not old.exists() and (d / f"qa-r{n - 1}.md").is_file():
        old.mkdir(parents=True)
        for p in [*(d / "qa").glob("AC-*"), *(d / "qa").glob("design")]:
            tempo_os.replace(p, old / p.name)


def owners(d):
    return {t: f"WO-{p.stem[3:]}" for p in reversed(orders(d)) for line in read(p).splitlines() if (m := check_doc.AC_DEF_RE.match(line)) for t in [m[1]]}


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--repo", required=True)
    p.add_argument("--worktree", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    d = Path(a.dir).resolve()
    name = re.fullmatch(r"qa-r(\d+)\.md", Path(a.out).name)
    if not name:
        p.error("--out is qa-r<N>.md")
    try:
        found = criteria(d)
        if not found:
            raise Fail(f"no criterion in spec.md, repro.md or a Work Order of {d}")
        now, a.head = git(a.worktree, "rev-parse", "HEAD"), git(a.worktree, "rev-parse", "--verify", f"{a.head}^{{commit}}")
        if now != a.head or git(a.worktree, "status", "--porcelain", "--untracked-files=no"):
            raise Fail(f"{a.worktree} is not clean at {a.head[:12]}")
        branch = git(a.worktree, "branch", "--show-current") or (tempo_state.read(d) or {}).get("task_branch") or "HEAD"
        checks = Checks(a, d)
        (d / "qa").mkdir(exist_ok=True)
        set_aside(d, int(name[1]))
        rows = {}
        try:
            for tag, text in found.items():
                rows[tag] = checks.check(tag, text)
                print(f"{tag}: {rows[tag][0]} | {rows[tag][2]}", flush=True)
        finally:
            checks.stop()
    except (Fail, OSError) as e:
        print(f"tempo_criteria: {e}", file=sys.stderr)
        return 2
    results = {t: r[0] for t, r in rows.items()}
    steps, (green, integrate), own = done_when(d, results), regression(d, a.head), owners(d)
    failed = [t for t, r in results.items() if r == "FAIL"] + [s[0] for s in steps if s[1] == "FAIL"] + (["the integrate"] if green == "FAIL" else [])
    left = [t for t, r in results.items() if r == "BLOCKED"]
    source = "spec.md" if (d / "spec.md").is_file() else "repro.md" if (d / "repro.md").is_file() else "wo-01.md"
    where = {"spec.md": "spec.md §3", "repro.md": "repro.md §5", "wo-01.md": "wo-01.md §2"}[source]
    text = "\n".join([
        f"# QA Report: {d.name} / R{name[1]}", f"Inputs: {source}, integration.md · Issued by: tempo_criteria.py", "",
        "## 1 Scope", f"- Branch: {branch} at {a.head} (tree {git(a.worktree, 'rev-parse', a.head + '^{tree}')})", f"- Criteria source: {where}", "",
        "## 2 Environment", *([f"- Stack started: {n}, `{c}`" for n, c in checks.env] or ["- Stack started: NIL"]), "- Devices and browsers: NIL",
        f"- Data: {'the seed command of the config' if checks.seed else 'NIL'}", "- Design reference: NIL", "- Mocked: NIL", "",
        "## 3 Criteria results", *(r[1] for r in rows.values()), *(f"- {dw}: {state}. By: {by}. Observed: {seen}" for dw, state, by, seen in steps), "",
        "## 4 Regression check", integrate, "",
        "## 5 Failures returned to build", *([f"- {t} to {own.get(t, 'WO-01')}: {rows[t][2]}" for t, r in results.items() if r == "FAIL"] or ["- NIL"]), "",
        "## 6 Result", "PASS" if not failed and not left else "FAIL", "", "## 7 Docs", "- NIL"]) + "\n"
    out = d / name[0]
    tempo_os.replace_text(out, text)
    faults, _ = check_doc.check_file(str(out), check_doc.load_templates())
    print("\n".join(faults), end="\n" if faults else "")
    print(f"QA: {out}  RESULT: {'FAIL' if failed or left else 'PASS'}  CHECK: {'FAIL' if faults else 'PASS'}")
    if left:
        print(f"LEFT: {', '.join(left)}")
    return 2 if faults else 1 if failed else 3 if left else 0


if __name__ == "__main__":
    sys.exit(main())
