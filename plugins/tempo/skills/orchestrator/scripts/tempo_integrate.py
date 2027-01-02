#!/usr/bin/env python3
"""TEMPO integrate: merge the orders, run the tests the change affects, typecheck and lint, and write the report.

  tempo_integrate.py <task dir> --kind WAVE|LAST|FIX --cfg CMD --repo R --worktree W --task-branch B
        --base SHA --base-branch NAME [--start REF] [--fix-path P ...] [--order WO-NN=<branch> ...] [--critical]
        [--repro FILE] [--extra CMD ...] [--docs CMD --home H --adr FOLDER ...] [--message TEMPLATE]
        [--commit-arg X ...] [--merge-only]
  tempo_integrate.py <task dir> --kind REBASE --onto REF [the same options; --order: the orders not merged yet]

  --base        the task's base commit; in a stack, the head of the PR below
  --start       where to create the task branch when it does not exist (default --base; bug flow: the repro branch)
  --fix-path    a FIX: test these files instead of what is new
  --order       the orders this integrate takes in, in dependency order; none after a rebase of the task branch, which
                holds them (their old branches would bring the old commits back)
  --critical    the state shows Critical: critical targets run too, scoped
  --repro       the bug's reproduction test file
  --place       '<test or command>=WO-NN' or '=BASE': the integrator's answer to a failure this script could not place
  --extra       a command the standing decisions add at LAST
  --docs        the docs script, with the docs line's --home and --adr: the ADR numbers and indexes are settled
  --message     the commit message template (`<cfg> names`), {type} and {summary} open

It merges each order in the integration worktree (made and set up when missing), drops a keep-out path one brought in,
settles the ADRs, and runs every command through tempo_run.py there. What it tests starts at the last green commit: the
head of the last report, when that is an ancestor; after a rebase that <task dir>/base-moves.jsonl records, that head's
copy on the new base, plus the files the task and the base both changed; else --base. The commands, each once:
  tests       those tempo_affected.py selects: named in a §5 (WAVE and LAST), the reproduction, changed, matching by
              name, importing a changed file, tests.always, tests.when; after a FAIL also what failed then
              A tests.slow file runs by the §5 lines that filter it, and whole once at LAST
  checks      typecheck and lint, per package when they take one; the build when there is no typecheck, or a lockfile,
              toolchain or build file changed (`tempo_config.py bars`)
  targets     the scoped lines of `<cfg> targets`, and --extra at LAST
No whole folder, package or suite runs: a §5 line, --extra or setting that asks for one is REFUSED and named.
A command that already passed on this very commit, in a builder's worktree too, is not run again: tempo_run.py prints
its result (REUSED), and the report cites that run.
A failing test is run again alone, then on the base commit in <task>-base (tempo_baseline.py keeps the result): it is
FLAKY, FAILS ON BASE (neither stops the task), or a failure returned to the order that owns it.
integration.md (integration-docs-<n>.md for a FIX with no code) is checked with check_doc.py. Prints
  INTEGRATE: MERGED  HEAD: <hash>  BARS: <bars>  TARGETS: <names|NIL>    exit 0, with --merge-only (orchestrator 3.9.1)
  INTEGRATE: DONE  REPORT: <path>
  RESULT: PASS|FAIL  HEAD: <hash>  BARS: <bars>       exit 0, or 1 on FAIL
  RETURNED: WO-NN (<test or command>)                 one per failure, on FAIL
  NOTE: <line>                                        what the PR names: SKIPPED, NO-TEST, REFUSED, NOT RUN, FLAKY ...
or, for what it cannot decide,
  INTEGRATE: AGENT | <reason>                         exit 3: call the integrator agent
The reasons: a merge conflict, a dirty or half-merged worktree, a folder in its place that is no worktree, two staged
ADRs with one number, a red run on the base commit that names no failure, a failure that several orders may own, a
command that cannot start (a test command only when none could), or no command to run. It never resolves a conflict and
never skips a test unsaid. Orders already merged then stay merged. Exit 2: usage.

--kind REBASE moves the task branch from --base onto --onto (`origin/<branch>` is fetched first), then each --order
branch onto it, in the worktrees they are checked out in. It settles the ADRs and runs the typecheck (else the build) of
the packages the task changes. Prints
  REBASE: DONE  HEAD: <hash>  FROM: <old head>  BASE: <the commit --onto names>      exit 0
  BOTH: <path>[  DOC] | BOTH: NIL    the files the task and the base both changed: what a retest covers (tempo_base.py moved)
  ORDER: WO-NN <old tip>..<new tip>, RENUMBERED, ADR-REF, NOTE: lines
    Run again after it succeeded, it moves nothing and gives the same FROM and BOTH until their retest is done,
    and a NOTE with the files whose conflict was, or may have been, resolved by hand.
  REBASE: SKIPPED (<command> fails after rebase, run <id>)      exit 1
  REBASE: AGENT | <reason>      exit 3: a conflict, or a dirty worktree; then, once they are known,
  OLD-BASE: <commit the task's own commits start after>  BASE: <new base>
After SKIPPED and AGENT every branch is back where it was.
Standard library only.
"""
import argparse
import json
import posixpath
import re
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_affected as ta  # noqa: E402
import tempo_base  # noqa: E402
import tempo_baseline  # noqa: E402
import tempo_os  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
CHECK = HERE.parents[1] / "document-standard" / "scripts" / "check_doc.py"
CARRIED = ("REFUSED", "NOT RUN", "FLAKY", "FAILS ON BASE", "CI")  # notes that hold for the task, not for one integrate

TOOLS = {fam: re.compile(rf"(?:^|[\s/;&|])(?:{rx})(?=\s|$)") for fam, rx in (  # the language a related-tests command reads
    ("js", r"jest|vitest|mocha|ava|npm|npx|pnpm|yarn|bunx?|node|deno|nx|turbo"), ("py", r"pytest|python[\d.]*|uv|poetry|tox"),
    ("dart", r"dart|flutter|melos"), ("java", r"mvnw?|gradlew?"), ("go", r"go"))}


class Agent(Exception):
    """The integrator agent has to do this one."""


def git(wt, *args, ok=False):
    r = subprocess.run(["git", "-C", str(wt), "-c", "core.quotePath=false", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode and not ok:
        raise Agent(f"git {args[0]}: {(r.stderr.strip() or 'failed').splitlines()[-1]}")
    return None if r.returncode else r.stdout.strip()


def holds(repo, head, commit):
    """Whether head's history holds the commit. A commit git no longer knows is not held."""
    return git(repo, "merge-base", "--is-ancestor", commit, head, ok=True) is not None


def own_tree(path):
    """Whether path is the top of a worktree. In a plain folder inside a checkout, git would act on that checkout."""
    top = git(path, "rev-parse", "--show-toplevel", ok=True)
    return bool(top) and Path(top).resolve() == Path(path).resolve()


def plain(text):
    """No double braces: the document checker reads them as a leftover placeholder, and a test name may hold them."""
    return re.sub(r"([{}])(?=\1)", r"\1 ", text)


def covers(templates, cmds, packages):
    """True when the orders ran one of these config commands: as it is, or filled for every touched package."""
    for t in filter(None, templates):
        rx = "".join(r"(\S+)" if i % 2 else re.escape(x) for i, x in enumerate(re.split(r"(\{\w+\})", ta.bare(t))))
        hits = [m for c in cmds if (m := re.fullmatch(rx, ta.bare(c)))]
        if hits and ("{" not in t or {p or "." for p in packages} <= {g.strip("'\"") for m in hits for g in m.groups()}):
            return True
    return False


def fill(template, **values):
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), template)


def cd_root(template):
    """The folder a template's leading `cd` names, with a slash at its end; empty for the repo root."""
    m = re.match(r"\s*cd\s+([^\s&;{]+)\s*(?:&&|;)", ta.bare(template))
    root = posixpath.normpath(m.group(1).strip("'\"")) + "/" if m else ""
    return "" if root == "./" else root


def related_files(template, cmd):
    """The repo files that fill {files} in cmd, or None when cmd is not this related-tests command."""
    head, _, tail = (template or "").partition("{files}")
    if not template or not (cmd.startswith(head) and cmd.endswith(tail) and len(cmd) > len(head) + len(tail)):
        return None
    try:
        return [cd_root(template) + p for p in shlex.split(cmd[len(head):len(cmd) - len(tail)])]
    except ValueError:
        return None


def under(template, paths):
    """The paths as a template's leading `cd` folder sees them; None for one outside it."""
    root = cd_root(template)
    return [p[len(root):] if p.startswith(root) else None for p in paths]


def aim(template, tests, packages, read=lambda p: ""):
    """commands.test_one for test files of one package, or None when it cannot take them."""
    spots = re.findall(r"\{(\w+)\}", template or "")
    if len({"pattern", "tests"} & set(spots)) != 1:
        return None
    pkg = ta.package_of(tests[0], packages)
    values = [t[len(pkg) + 1:] if pkg else t for t in tests] if {"package", "module"} & set(spots) else under(template, tests)
    if None in values:
        return None
    folder = pkg or "."
    if re.search(r"-Dtest=|--tests\b", template):
        values = [posixpath.basename(ta.noext(v)) for v in values]
    elif re.search(r"\s-run\b", template) and tests[0].endswith(".go"):
        found = [n for t in tests for n in re.findall(r"^func (Test\w+)\(", read(t), re.M)]
        if not found or len({posixpath.dirname(t) for t in tests}) > 1:
            return None
        values = [f"^({'|'.join(found)})$"]
        if re.search(r"go test[^&;|]*\{package\}", template):
            folder = "./" + posixpath.dirname(tests[0])
    elif re.search(r"\s-m\s+unittest\b", template):
        values = [ta.noext(v).replace("/", ".") for v in values]
    text = " ".join(shlex.quote(v) for v in values)
    return fill(template, package=shlex.quote(folder), module=shlex.quote(folder), pattern=text, tests=text)


def last_report(text):
    """What the last code integrate proved: its head, result, kind, run lines, what failed, and its carried notes."""
    runs = re.findall(r"^- (FAILED (?:\([^`]*\) )?)?(`+)(.+?)\2: exit -?\d+, run (\S+), TREE ([0-9a-f]{7,40}) .*$", text, re.M)
    heads = {r[4] for r in runs}
    result = re.search(r"^## 5 Result\s+(PASS|FAIL)\b", text, re.M)
    if len(heads) != 1 or not result:
        return None
    failed = []  # (command, a Work Order's §5 names it, its test files)
    for mark, _, cmd, _, _ in runs:
        if mark:
            of, _, tests = mark[len("FAILED "):].strip()[1:-1].partition(": ")
            failed.append((cmd, of == "§5", [t for t in tests.split(", ") if t]))
    if result.group(1) == "FAIL" and not failed:  # nothing says what was left red
        return None
    kind = re.search(r"^- Bars: \w+ \((\w+)\)", text, re.M)
    return SimpleNamespace(head=heads.pop(), kind=kind.group(1) if kind else None, failed=failed, passed=not failed,
                           lines=[x for x in text.splitlines() if re.match(r"- `+.+: exit 0, run \S+, TREE ", x)],
                           notes=[x[2:] for x in text.splitlines() if x.startswith(tuple(f"- {t}: " for t in CARRIED))])


class Integrate:
    def __init__(self, a):
        self.a, self.d, self.wt = a, Path(a.dir).resolve(), Path(a.worktree).resolve()
        self.config, self.lines, self.notes, self.returned, self.edits = {}, [], [], [], []
        self.rulings = dict(x.rsplit("=", 1) for x in a.place)
        self.done = {}  # command -> exit code
        self.tested = set()  # the commands that ran test files, whatever those are called
        self.asked = set()  # the commands of every order's §5
        self._base = None
        self.bases = ""  # REBASE: the old and the new base, for the agent

    # ---------- commands ----------

    def cfg(self, *args):
        r = subprocess.run([*tempo_os.split(self.a.cfg), *args, "--repo", self.a.repo], capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            raise Agent(f"config {args[0]}: {(r.stderr.strip() or r.stdout.strip() or 'failed').splitlines()[-1]}")
        return r.stdout.strip()

    def command(self, name):
        commands = self.config.get("commands") or {}
        return (commands.get("test_local") if name == "test_one" else None) or commands.get(name)

    def execute(self, cmd, where=None, heavy=False, again=False):
        """One command through tempo_run.py, which adds the config's env. A kill from outside is run again once.
        again: run it even when it passed on this commit before."""
        where = where or self.wt
        for _ in (1, 2):
            r = subprocess.run([sys.executable, str(HERE / "tempo_run.py"), "--task", str(self.d), "--in", str(where), *(["--heavy"] if heavy else []),
                                *(["--again"] if again else []), "--max", "0", "--", cmd], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
            joined = re.search(r"^JOINED: ", r.stdout, re.M)  # someone may stop a run this one only waited on
            if not r.stdout.startswith("KILLED:") and not (joined and re.search(r"^(?:KILLED:|RUN: .* STOPPED by )", r.stdout, re.M)):
                break
        else:
            raise Agent(f"killed twice from outside: {cmd}")
        tree = re.search(r"^TREE: (\S+) (clean|dirty)\s+AT: (.+)$", r.stdout, re.M)
        log = re.search(r"^RUN: .*LOG: (.+)$", r.stdout, re.M)
        reused = re.search(r"^REUSED: ", r.stdout, re.M)  # it passed on this commit, maybe in a builder's worktree
        if not tree or not log or (not reused and Path(tree.group(3)).resolve() != Path(where).resolve()):
            raise Agent(f"no TREE line for the worktree: {cmd}")
        text = Path(log.group(1)).read_text(encoding="utf-8", errors="replace") if r.returncode else ""
        return SimpleNamespace(code=r.returncode, id=Path(log.group(1)).parent.name, text=text,
                               tree=f"TREE {tree.group(1)} {tree.group(2)} AT {tree.group(3)}")

    def run(self, cmd, tests=(), kind="test"):
        """Run it once and record it; a red one is judged. tests: the test files it runs."""
        if cmd in self.done:
            return
        r = self.execute(cmd, heavy=kind in ("target", "build"))
        self.done[cmd] = r.code
        tick = "``" if "`" in cmd else "`"
        if r.code in (126, 127) and kind == "test":
            self.notes.append(f"NOT RUN: {tick}{cmd}{tick}: it cannot start here (exit {r.code}, run {r.id})")
            return
        if tests:
            self.tested.add(cmd)
        if r.code in (124, 126, 127):
            raise Agent(f"{'timed out' if r.code == 124 else 'cannot start'}: {cmd}")
        verdict = self.judge(cmd, list(tests), kind, r) if r.code else None
        mark = f"FAILED ({'§5' if cmd in self.asked else 'run'}: {', '.join(tests)}) " if verdict else ""
        self.lines.append(f"- {mark}{tick}{cmd}{tick}: exit {r.code}, run {r.id}, {r.tree}")

    # ---------- a red command ----------

    def judge(self, cmd, tests, kind, first):
        """True when the change broke it. Flaky and already red on the base: a note, and the task goes on."""
        units = [(cmd, tests)]
        if len(tests) > 1 and all(self.aimed([t]) for t in tests):
            units = [(self.aimed([t]), [t]) for t in tests]
        broken, seen = False, False
        for unit, mine in units:
            alone = first if kind in ("check", "build") else self.execute(unit, again=True)  # a check gives the same answer twice
            if alone.code == 0:
                continue
            seen, what = True, ", ".join(mine) or unit
            if alone.code in (124, 126, 127):
                raise Agent(f"exit {alone.code} when run again alone: {unit}")
            ruling = self.rulings.get(what)
            if ruling == "BASE":
                self.notes.append(f"FAILS ON BASE: {what}: the integrator compared it with {self.a.base[:12]}")
                continue
            read = tempo_baseline.failed_names if kind not in ("check", "build") else lambda t: tempo_baseline.problems(t, self.wt)
            now, before = read(alone.text), self.on_base(unit, mine, read)
            if "*" in before and not ruling:  # the base may have stopped before it reached what fails here
                raise Agent(f"red here and on the base, and the base log names no failure to compare: {what}  RUN: {alone.id}")
            if not before or "*" in before:
                new = now or {"no failing test named"}
            else:  # no name: the base names its failures, this head does not get that far
                new = now - before if now else {"it does not load"}
            if not new:
                self.notes.append(f"FAILS ON BASE: {what}: red on {self.a.base[:12]} too, not from this change")
                continue
            owner = ruling or self.owner(mine, alone.text)
            if not owner:
                raise Agent(f"red, and more than one order may own it: {what}  RUN: {alone.id}")
            broken = True
            self.returned.append((owner, what, "; ".join(sorted(new)[:5])[:300], alone.id))
        if not seen:
            self.notes.append(f"FLAKY: {', '.join(tests) or cmd}: failed once (run {first.id}), passed when run again alone")
        return broken

    def on_base(self, cmd, tests, read):
        """The names that fail on the base commit; empty when it passes there or the test is new; {'*'} when none is named."""
        a = self.a
        if any(git(a.repo, "cat-file", "-e", f"{a.base}:{t}", ok=True) is None for t in tests):
            return set()
        base = git(a.repo, "rev-parse", f"{a.base}^{{commit}}")
        cache, key = tempo_baseline.cache_path(a.repo, base, "tests"), " ".join(cmd.split())
        ran, fails = tempo_baseline.read_cache(cache)
        if key not in ran:
            r = self.execute(cmd, self.base_tree(base))
            if r.code in (124, 126, 127):
                raise Agent(f"exit {r.code} on the base commit, so nothing to compare with: {cmd}")
            names = (read(r.text.replace(str(self._base), "")) or {"*"}) if r.code else set()
            if "*" not in names:  # nothing to compare with: no later task may trust it
                tempo_baseline.record(cache, [key], {(key, n) for n in names})
            return names
        return {n for f, n in fails if f == key}

    def base_tree(self, base):
        if not self._base:
            name = self.wt.name[:-4] if self.wt.name.endswith("-int") else self.wt.name
            path, n = self.wt.parent / f"{name}-base", 1
            while path.exists() and not own_tree(path):  # what a removal left behind: never run git or a test there
                n += 1
                path = self.wt.parent / f"{name}-base-{n}"
            if path.exists():  # a crash left it
                git(path, "checkout", "-q", "--detach", base)
            else:
                git(self.a.repo, "worktree", "add", "-q", "--detach", str(path), base)
            self._base = path
            self.setup(path)
        return self._base

    def drop_base_tree(self):
        if self._base:
            for step in self.cfg("teardown", "--worktree", str(self._base)).splitlines():
                if step.strip() and not step.startswith("#"):
                    subprocess.run(tempo_os.shell(step), cwd=self._base, capture_output=True, stdin=subprocess.DEVNULL)
            git(self.a.repo, "worktree", "remove", "--force", str(self._base), ok=True)

    def owner(self, tests, text):
        """The one order a failure belongs to: the only one taken in, else the only one that changed the test or what
        selected it, else (a check) the only one whose file the output names. With none taken in, by each §3 IN."""
        if len(self.merged) == 1:
            return self.merged[0][0]
        if not self.merged and len(self.order_files) == 1:
            return next(iter(self.order_files))
        why = {p for t in self.found["tests"] if t["test"] in tests for p in t["because"]} | set(tests)
        hits = [n for n, files in self.order_files.items() if files & why]
        if not tests:
            says = lambda p: re.search(rf"(?<![\w.-]){re.escape(p)}(?![\w-])", text)
            hits = [n for n, files in self.order_files.items() if any(says(p) or ((k := ta.package_of(p, self.packages)) and says(p[len(k) + 1:])) for p in files)]
        return hits[0] if len(hits) == 1 else None

    # ---------- the tree ----------

    def setup(self, tree):
        for step in self.cfg("setup", "--worktree", str(tree)).splitlines():
            if step.strip() and not step.startswith("#"):
                r = subprocess.run(tempo_os.shell(step), cwd=tree, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                if r.returncode:
                    raise Agent(f"worktree setup failed: {step[:80]}: {(r.stderr.strip() or 'no output').splitlines()[-1]}")

    def order_text(self, name):
        try:
            return (self.d / f"{name.lower()}.md").read_text(encoding="utf-8")
        except OSError:
            return ""

    def commit(self, kind, summary, *paths):
        git(self.wt, "commit", "-q", "-m", fill(self.a.message, type=kind, summary=summary), *self.a.commit_arg, *(["--", *paths] if paths else []))

    def take_in(self):
        """Merge the orders. Every check comes before the first change; a conflict leaves that order out."""
        a = self.a
        branch = f"refs/heads/{a.task_branch}"
        at = git(a.repo, "rev-parse", "-q", "--verify", branch, ok=True)
        start = at or git(a.repo, "rev-parse", f"{a.start or a.base}^{{commit}}")
        self.merged = []
        for spec in a.order:
            name, _, order = spec.partition("=")
            tip = git(a.repo, "rev-parse", "-q", "--verify", f"refs/heads/{order}", ok=True)
            if not tip:
                raise Agent(f"no branch {order}")
            if git(a.repo, "merge-base", "--is-ancestor", a.base, tip, ok=True) is None:
                raise Agent(f"{order} does not hold the base {a.base}: it was cut before a rebase")
            self.merged.append((name, order, tip))
        if git(a.repo, "merge-base", "--is-ancestor", a.base, start, ok=True) is None:
            raise Agent(f"{a.task_branch} does not hold the base {a.base}")
        fresh = self.ready(branch, at, start)
        for name, order, tip in self.merged:
            if git(self.wt, "merge-base", "--is-ancestor", tip, "HEAD", ok=True) is not None:
                continue
            if git(self.wt, "merge-base", "--is-ancestor", "HEAD", tip, ok=True) is not None:
                git(self.wt, "merge", "-q", "--ff-only", tip)
                continue
            goal = re.search(r"^## 1 Objective\s+(\S.*)$", self.order_text(name), re.M)
            title = re.sub(r"\b(?:WO|T|ESC)-\d+\b", "", goal.group(1)).strip(" .")[:60] if goal else "an order's work"
            r = subprocess.run(["git", "-C", str(self.wt), "merge", "-q", "--no-ff", "-m", f"Merge {title}", tip], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            if r.returncode:
                paths = git(self.wt, "diff", "--name-only", "--diff-filter=U", ok=True) or ""
                git(self.wt, "merge", "--abort", ok=True)
                raise Agent(f"conflict merging {name} in {', '.join(paths.split())}" if paths
                            else f"cannot merge {name}: {((r.stderr or r.stdout).strip() or 'failed').splitlines()[-1]}")
        self.drop_kept_out()
        self.settle_adrs()
        self.head = git(self.wt, "rev-parse", "HEAD")
        return fresh

    def ready(self, branch, at, start):
        """The integration worktree, clean and on the task branch, made when missing. True when it was made."""
        a = self.a
        fresh = not self.wt.exists() or (self.wt.is_dir() and not any(self.wt.iterdir()))
        if not fresh:
            if not own_tree(self.wt):
                raise Agent(f"{self.wt} is a folder, not a worktree: move it away, never run git in it")
            if git(self.wt, "status", "--porcelain", "--untracked-files=no"):
                raise Agent("the integration worktree has uncommitted changes")
            for name in ("rebase-merge", "rebase-apply", "MERGE_HEAD"):
                if Path(self.wt, git(self.wt, "rev-parse", "--git-path", name)).exists():
                    raise Agent(f"the integration worktree holds an unfinished {name}")
        if not at:
            git(a.repo, "branch", a.task_branch, start)
        if fresh:
            git(a.repo, "worktree", "add", "-q", str(self.wt), a.task_branch)
        elif git(self.wt, "symbolic-ref", "-q", "HEAD", ok=True) != branch:
            git(self.wt, "checkout", "-q", a.task_branch)
        return fresh

    def replay(self, tree, onto, old, branch):
        """The branch's commits after `old`, on top of onto. Merge commits drop out: the history becomes one line."""
        r = subprocess.run(["git", "-C", str(tree), "-c", "rebase.updateRefs=false", "-c", "rebase.autoStash=false", "-c", "core.quotePath=false",
                            "rebase", "-q", "--no-rebase-merges", "--onto", onto, old, branch], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL)
        if r.returncode:
            paths = git(tree, "diff", "--name-only", "--diff-filter=U", ok=True) or ""
            raise Agent(f"conflict in {', '.join(paths.split())} on {branch}" if paths
                        else f"cannot rebase {branch}: {((r.stderr or r.stdout).strip() or 'failed').splitlines()[-1]}")

    def put_back(self, moved):
        """Every branch a rebase touched, at its old tip again, the task branch last: the worktree ends on it. An order's
        own worktree may hold work that came in meanwhile: that is never reset away, but named."""
        lost = []
        for tree, branch, tip, new in reversed(moved):
            if any(Path(tree, git(tree, "rev-parse", "--git-path", n)).exists() for n in ("rebase-merge", "rebase-apply")):
                git(tree, "rebase", "--abort", ok=True)
            if tree != self.wt:
                if git(tree, "rev-parse", f"refs/heads/{branch}") == new and git(tree, "symbolic-ref", "-q", "HEAD", ok=True) == f"refs/heads/{branch}":
                    git(tree, "reset", "-q", "--keep", tip, ok=True)
                if git(tree, "rev-parse", f"refs/heads/{branch}") != tip:
                    lost.append(f"{branch} to {tip}")
                continue
            git(tree, "checkout", "-q", branch, ok=True)
            if git(tree, "symbolic-ref", "-q", "HEAD", ok=True) == f"refs/heads/{branch}":  # never reset another branch
                git(tree, "reset", "-q", "--hard", tip, ok=True)
            if git(tree, "rev-parse", f"refs/heads/{branch}") != tip:
                lost.append(f"{branch} to {tip}")
        if lost:
            raise Agent(f"could not put back {', '.join(lost)}: do that first")

    def undo(self, moved, setup):
        """put_back, and the old base's dependencies again when the new base's were installed."""
        self.put_back(moved)
        if setup:
            try:
                self.setup(self.wt)
            except Agent as e:
                print(f"NOTE: the dependencies of the old base are not back: {e}")

    def unrecorded(self, head, onto):
        """Record a move that nobody wrote down (the session died after it). It shows when the last integrated head is
        not in head's history, no recorded move leads there, and head sits on a newer base. That base is where head
        meets `onto`, which may have moved on since."""
        report = self.d / "integration.md"
        last = last_report(report.read_text(encoding="utf-8", errors="replace")) if report.exists() else None
        base = git(self.a.repo, "merge-base", head, onto, ok=True)
        if not last or not base or git(self.a.repo, "cat-file", "-e", f"{last.head}^{{commit}}", ok=True) is None:
            return
        if holds(self.a.repo, last.head, base) or holds(self.a.repo, head, last.head) or any(holds(self.a.repo, head, m["to"]) for m in tempo_base.moves(self.d)):
            return
        both = tempo_base.shared(self.a.repo, tempo_base.fork(self.a.repo, self.a.base, last.head, base), last.head, base)
        tempo_base.record(self.d, last.head, head, both, both)
        self.notes.append("a move was not recorded: its conflicts may have been resolved by hand")

    def rebase(self):
        a = self.a
        self.config = json.loads(self.cfg("resolve", "--format", "json"))["config"]
        remote, _, name = a.onto.partition("/")
        if name and remote in git(a.repo, "remote").split():
            git(a.repo, "fetch", "-q", remote, f"+refs/heads/{name}:refs/remotes/{remote}/{name}")
        onto = git(a.repo, "rev-parse", f"{a.onto}^{{commit}}")
        self.merged, orders = [], []
        trees = {ref: Path(path) for path, ref, _ in tempo_base.worktrees(a.repo) if ref}
        for spec in a.order:
            wo, _, order = spec.partition("=")
            tip = git(a.repo, "rev-parse", "-q", "--verify", f"refs/heads/{order}", ok=True)
            if not tip:
                raise Agent(f"no branch {order}")
            tree = trees.get(f"refs/heads/{order}", self.wt)
            if tree != self.wt and git(tree, "status", "--porcelain", "--untracked-files=no"):
                raise Agent(f"{tree} has uncommitted changes")
            orders.append((wo, order, tip, tree))
        branch = f"refs/heads/{a.task_branch}"
        at = git(a.repo, "rev-parse", "-q", "--verify", branch, ok=True)
        if self.ready(branch, at, at or git(a.repo, "rev-parse", f"{a.start or a.base}^{{commit}}")):
            self.setup(self.wt)  # the next integrate finds the worktree and does not prepare it
        was = git(self.wt, "rev-parse", "HEAD")
        old = tempo_base.fork(a.repo, a.base, was, onto)
        self.bases = f"\nOLD-BASE: {old}  BASE: {onto}"
        both = tempo_base.shared(a.repo, old, was, onto)
        self.unrecorded(was, onto)
        left = tempo_base.pending(a.repo, self.d, was)
        moved, tips, installed = [(self.wt, a.task_branch, was, None)], [], False
        try:
            self.replay(self.wt, onto, old, a.task_branch)
            a.base = onto
            self.settle_adrs()
            self.head = git(self.wt, "rev-parse", "HEAD")
            if any(p.rpartition("/")[2] in ta.MANIFESTS for p in git(self.wt, "diff", "--name-only", was, self.head).splitlines()):
                installed = True
                self.setup(self.wt)
            self.files = set(ta.files_at(self.wt, self.head))
            self.packages = ta.packages_in(self.files)
            self.order_files = {"the rebase": set()}
            code = [p for p in git(self.wt, "diff", "--name-only", "--no-renames", f"{onto}..{self.head}").splitlines() if not ta.no_code(self.config, [p])]
            check = "typecheck" if self.command("typecheck") or self.command("typecheck_scoped") else "build"
            for cmd, kind in self.check_lines([(check, "check" if check == "typecheck" else "build")], {ta.package_of(p, self.packages) for p in code}) if code else ():
                self.run(cmd, kind=kind)
                if self.returned:
                    self.undo(moved, installed)
                    print(f"REBASE: SKIPPED ({cmd} fails after rebase, run {self.returned[0][3]})")
                    return 1
            for wo, order, tip, tree in orders:
                # one cut from another order's branch (a chain) goes onto that order's new tip, which holds its commits already
                below = next(((o, n) for o, n in reversed(tips) if o != was and holds(a.repo, tip, o)), None)
                start, target = below or (was if holds(a.repo, tip, was) else git(a.repo, "merge-base", was, tip), self.head)
                # the checks above are minutes old, and a rebase that never started must not be put back
                if tree != self.wt and git(tree, "status", "--porcelain", "--untracked-files=no"):
                    raise Agent(f"{tree} has uncommitted changes")
                if git(a.repo, "rev-parse", f"refs/heads/{order}") != tip:
                    raise Agent(f"{order} got a new commit during the rebase")
                moved.append((tree, order, tip, None))
                self.replay(tree, target, start, order)
                new = git(a.repo, "rev-parse", f"refs/heads/{order}")
                moved[-1] = (tree, order, tip, new)
                tips.append((tip, new))
            if git(self.wt, "symbolic-ref", "-q", "HEAD", ok=True) != branch:
                git(self.wt, "checkout", "-q", a.task_branch)
        except BaseException as e:
            self.undo(moved, installed and isinstance(e, Exception))
            raise
        finally:
            self.drop_base_tree()
        if self.head != was:
            tempo_base.record(self.d, was, self.head, both)
        elif left:  # it had moved already, and nothing shows that the retest is done
            was = left[-1]["from"]
        both = tempo_base.with_pending(both, left)
        if by_hand := list(dict.fromkeys(p for m in left for p in m["resolved"])):
            self.notes.append(f"RESOLVED BY HAND in a move not retested yet, so review: {', '.join(by_hand)}")
        print(f"REBASE: DONE  HEAD: {self.head}  FROM: {was}  BASE: {onto}")
        print("\n".join(tempo_base.both_lines(both, self.config) + [f"ORDER: {wo} {tip}..{new}" for (wo, *_), (tip, new) in zip(orders, tips)]
                        + self.edits + [f"NOTE: {n}" for n in self.notes]))
        return 0

    def drop_kept_out(self):
        """A worktree.link or worktree.copy path an order committed leaves the branch again."""
        keep = self.config.get("worktree") or {}
        keep = [k.rstrip("/") for k in [*(keep.get("link") or []), *(keep.get("copy") or [])]]
        paths = git(self.wt, "diff", "--name-only", "--diff-filter=d", f"{self.a.base}..HEAD").splitlines()
        for k in dict.fromkeys(k for p in paths for k in keep if p == k or p.startswith(k + "/")):
            if git(self.wt, "ls-tree", "--name-only", self.a.base, "--", k):
                raise Agent(f"keep-out path in the diff, and the base tracks it: {k}")
            git(self.wt, "rm", "-r", "-q", "--cached", "--", k)
            self.commit("chore", f"drop {k} from the branch")
            self.edits.append(f"DROPPED `{k}`: a worktree.link or worktree.copy path an order committed")

    def settle_adrs(self):
        a = self.a
        if not a.docs:
            return
        folders = [x for f in a.adr for x in ("--adr", f)]
        docs = lambda *args: subprocess.run([*tempo_os.split(a.docs), *args, "--repo", str(self.wt), *(["--home", a.home] if a.home else []), *folders],
                                            capture_output=True, text=True, encoding="utf-8")
        if a.home and Path(a.home).is_absolute() and not Path(a.home).resolve().as_posix().startswith(self.wt.as_posix() + "/"):  # LOCAL
            new = self.d / "docs" / "new"  # the docs this task staged
            for line in docs("status", "--task-dir", str(self.d)).stdout.splitlines():
                if line.startswith("ADR-DUP ") and len({f for f in line.split(" ")[2:] if any(new.rglob(posixpath.basename(f)))}) > 1:
                    raise Agent(f"two staged ADRs share a number: {line}")
            return
        r = docs("adr", "settle", "--base", a.base, *[x for _, b, _ in self.merged for x in ("--order", b)],
                 "--commit-message", fill(a.message, type="docs", summary="renumber ADR / refresh ADR index"),
                 *[f"--commit-arg={x}" for x in a.commit_arg])
        if r.returncode:
            raise Agent(f"ADR numbers: {(r.stderr.strip() or 'failed').splitlines()[-1]}")
        for line in r.stdout.splitlines():
            m = re.match(r"RENUMBERED (.+) -> (.+?): (.*)", line)
            if m:
                self.edits.append(f"RENUMBERED `{m.group(1)}` -> `{m.group(2)}`: {m.group(3)}")
            elif line.startswith("ADR-REF "):
                self.edits.append(f"{line}: left as it is, it may mean either ADR")
            elif line.startswith("INDEX "):
                self.edits.append(f"{line[6:]}: regenerated")

    # ---------- what runs ----------

    def aimed(self, tests):
        return aim(self.command("test_one"), tests, self.packages, lambda p: git(self.wt, "show", f"HEAD:{p}", ok=True) or "")

    def named(self, cmd):
        """The test files a command names, those the change removed included."""
        files = self.files | self.gone
        found = ta.tests_in(cmd, files)
        if re.search(r"-Dtest=|--tests\b", cmd):  # these name the class
            found += [f for f in files if f not in found and ta.is_test(f) and re.search(rf"\b{re.escape(posixpath.basename(ta.noext(f)))}\b", cmd)]
        return found

    def living(self, cmd, named):
        """The command without the test files the change removed; None when none is left or they cannot be taken out."""
        live, both = [t for t in named if t in self.files], self.files | self.gone
        for lost in [t for t in named if t not in self.files]:
            cuts = (re.sub(rf" {re.escape(w)}(?=\s|$)", "", cmd, count=1) for w in cmd.split()[1:]) if live else ()
            cmd = next((c for c in cuts if (left := ta.tests_in(c, both)) and lost not in left and set(live) <= set(left)), None)
            if not cmd:
                return None
        return cmd

    def order_plan(self, names):
        """The runnable §5 lines of these orders: [(command, the tests it names, SLOW)]. The rest is named in the report."""
        out = []
        for name in names:
            text = self.order_text(name)
            for _, kind, what in ta.order_lines(text):
                if kind == "CI":
                    self.notes.append(f"CI: {what}")
                elif kind == "BAD":
                    self.notes.append(f"NOT RUN: a §5 line of {name} is not one command: {what[:120]}")
                elif kind in ("RUN", "SLOW"):
                    why = ta.whole_run(what, self.config, self.files)
                    if why:
                        self.notes.append(f"REFUSED: `{what}` ({name}): {why}")
                    else:
                        tests = self.named(what)
                        self.notes += [f"MISSING: {t} (order): the change removed it" for t in tests if t not in self.files]
                        out.append((self.living(what, tests), [t for t in tests if t in self.files], kind == "SLOW"))
        return out

    def run_tests(self, last, extra):
        a, slow = self.a, set((self.config.get("tests") or {}).get("slow") or [])
        final = a.kind == "LAST" and not (last and last.kind == "LAST")
        self.asked = {what for wo in self.d.glob("wo-*.md") for _, kind, what in ta.order_lines(self.order_text(wo.stem)) if kind in ("RUN", "SLOW")}
        lines = self.order_plan([n for n, _, _ in self.merged]) if a.kind != "FIX" else []
        self.found = ta.affected(self.wt, self.since, self.head, paths=self.paths, config=self.config,
                                 orders=[t for _, tests, _ in lines for t in tests], repro=a.repro)
        whole = self.found if self.since == a.base and not self.paths else ta.affected(self.wt, a.base, self.head, config=self.config, repro=a.repro)
        self.notes += ta.notes({**whole, "missing": self.found["missing"]})
        want = [t["test"] for t in self.found["tests"]]
        related, again = self.command("test_related"), []
        for cmd, order, tests in last.failed if last else []:  # what was red, then only what the fix affects
            files = related_files(related, cmd)
            if files is not None:  # filled again below, without the files the fix removed
                again += files
                continue
            if any(p.startswith(cd_root(cmd) or "\0") for p in self.moved) and not any(p.startswith(cd_root(cmd)) for p in self.files):
                continue  # the check of a package the fix removed
            tests = tests or self.named(cmd)
            live = [t for t in tests if t in self.files]
            self.notes += [f"MISSING: {t} (it failed before): the change removed it" for t in tests if t not in self.files]
            now = None if order and cmd not in self.asked else self.living(cmd, tests)
            if now:
                self.run(now, live, "test" if live else "check")
            else:  # no order asks for this command any more, or it names a removed file
                want += [t for t in live if t not in want]
        for cmd, tests, _ in lines:
            if cmd:
                self.run(cmd, tests, "test" if tests else "check")
        done = {t for cmd, code in self.done.items() if code not in (126, 127) for t in ta.tests_in(cmd, self.files) if not ta.filtered(cmd)}
        filters = [(c, t) for c, t, _ in (lines or self.order_plan(sorted(p.stem.upper() for p in self.d.glob("wo-*.md")))) if c]
        if final:
            want += [t["test"] for t in whole["tests"] if t["test"] in slow and t["test"] not in want]
        else:
            for t in [t for t in want if t in slow]:
                mine = [c for c, tests in filters if t in tests]
                for cmd in mine:
                    self.run(cmd, [t])
                if mine or a.kind == "WAVE":  # whole at LAST
                    want.remove(t)
        if related:  # the runner finds the tests of the files it is given; the import search keeps the rest
            many = {s["path"] for s in self.found["skipped"]}
            files = [p for p in dict.fromkeys([*self.found["paths"], *again]) if p in self.files and ta.family(p) and not ta.is_test(p) and p not in many]
            files = [p for p, seen in zip(files, under(related, files)) if seen]
            line = re.sub(r"^\s*cd\s+\S+\s*(?:&&|;)", "", ta.bare(related))
            speaks = next((fam for fam, rx in TOOLS.items() if rx.search(line)), None)
            files = [p for p in files if speaks in (None, ta.family(p))]
            if files:
                self.run(fill(related, files=" ".join(shlex.quote(p) for p in under(related, files))), kind="related")
            if speaks or len({ta.family(p) for p in files}) == 1:  # else nothing says which files it understood
                only = {t["test"] for t in self.found["tests"] if t["groups"] == ["import"] and set(t["because"]) <= set(files)}
                want = [t for t in want if t not in only]
        batches = {}
        for t in want:
            if t in done:
                continue
            one = "{tests}" in (self.command("test_one") or "")  # it takes several files
            batches.setdefault((ta.package_of(t, self.packages), "" if one else t), []).append(t)
        for tests in batches.values():
            groups = [tests] if self.aimed(tests) else [[t] for t in tests]
            for group in groups:
                cmd = self.aimed(group) or next((c for c, named in filters if group[0] in named), None)
                if cmd:
                    self.run(cmd, group)
                else:
                    self.notes.append(f"NOT RUN: {group[0]}: commands.test_one does not take it")
        for cmd in extra:
            why = ta.whole_run(cmd, self.config, self.files)
            if why:
                self.notes.append(f"REFUSED: `{cmd}` (a saved decision): {why}")
            else:
                self.run(cmd, ta.tests_in(cmd, self.files), "extra")
        absent = [c for c, code in self.done.items() if code in (126, 127)]
        if not [c for c in self.done if c not in absent and (c in self.tested or ta.tests_in(c, self.files) or c in extra or related_files(related, c))]:
            if absent:  # a missing tool or a broken worktree setup is no pass
                raise Agent(f"cannot start, and no other test ran: {absent[0]}")
            if want and not related:
                raise Agent(f"no command could run an affected test: {want[0]}")

    def dependents(self, touched):
        """The packages whose package file depends on a touched one."""
        names = {n: f for n, f in ta.package_names(self.wt, self.head, self.files).items() if f in touched}
        out = set()
        for path, text in ta.read_at(self.wt, self.head, [f for f in self.files if posixpath.basename(f) in ta.PACKAGE_MARKERS]).items():
            here = posixpath.dirname(path)
            near = {posixpath.normpath(posixpath.join(here, x)) for x in re.findall(r"(\.\.?/[\w./-]+)", text)}
            if here not in touched and (near & touched or any(re.search(rf"""^\s*["']?{re.escape(n)}["']?\s*[:@ ]""", text, re.M) for n in names)):
                out.add(here)
        return out

    def checks(self, paths):
        """Typecheck, the build when `bars` calls for it, and lint, unless a §5 command ran them already."""
        code = [p for p in paths if not ta.no_code(self.config, [p])]
        touched = {ta.package_of(p, self.packages) for p in code}
        if not code:
            return
        wanted = [("typecheck", "check")] + ([("build", "build")] if ta.build_reason(self.config, paths) else []) + [("lint", "check")]
        for cmd, kind in self.check_lines(wanted, touched, list(self.done)):
            self.run(cmd, kind=kind)

    def check_lines(self, wanted, touched, cmds=()):
        """(command, kind) for each wanted config command, per package when it takes one, less what cmds ran already."""
        for name, kind in wanted:
            wide, scoped = self.command(name), self.command(f"{name}_scoped")
            if not wide and not scoped or covers([scoped, wide], cmds, touched):
                continue
            template = wide if not scoped or (wide and "" in touched) else scoped
            if not {"{package}", "{module}"} & set(re.findall(r"\{\w+\}", template)):
                yield template, kind
                continue
            for pkg in sorted(touched | (self.dependents(touched - {""}) if name != "lint" else set())):
                yield fill(template, package=shlex.quote(pkg or "."), module=shlex.quote(pkg or ".")), kind

    def carried_on(self, head):
        """The copy of an integrated head on the branch the recorded base moves left, and the paths to test for them:
        what the task added before a move, and what it and the base both changed."""
        paths = []
        for m in tempo_base.moves(self.d):
            if holds(self.wt, m["from"], head):
                paths += [*git(self.wt, "diff", "--name-only", "--no-renames", f"{head}..{m['from']}").splitlines(), *m["both"]]
                head = m["to"]
        return head, paths

    def targets(self, paths, last):
        """The scoped lines of the platform targets. At LAST a run: final or critical one gets the task's whole diff."""
        a, late = self.a, set()
        for t in self.config.get("targets") or []:
            if t.get("run", "critical" if t.get("advisory") else "routine") in ("final", "critical"):
                late.add(t.get("name"))
        if not self.config.get("targets"):
            return []
        flags = (["--final"] if a.kind == "LAST" else ["--fix"] if a.kind == "FIX" else []) + (["--critical"] if a.critical else [])
        ask = lambda p: [x.split("\t") for x in self.cfg("targets", "--ref", self.head, "--paths", *p, *flags).splitlines() if "\t" in x] if p else []
        first = a.kind == "LAST" and not (last and last.kind == "LAST")
        got = [x for x in ask(paths) if not (first and x[0] in late)]
        if first and late:
            got += [x for x in ask(git(self.wt, "diff", "--name-only", f"{a.base}..{self.head}").splitlines()) if x[0] in late]
        return [(x[0], x[1]) for x in got]

    def go(self):
        a = self.a
        self.config = json.loads(self.cfg("resolve", "--format", "json"))["config"]
        fresh = self.take_in()
        report = self.d / "integration.md"
        last = last_report(report.read_text(encoding="utf-8", errors="replace")) if report.exists() else None
        since, more = last.head if last else None, []
        if last and not holds(self.wt, self.head, since):
            since, more = self.carried_on(since)
        if last and not (holds(self.wt, self.head, since) and holds(self.wt, since, a.base)):
            last, more = None, []  # a rebase nobody recorded left it behind: the whole task diff is new on this base
        self.since = since if last else git(self.wt, "rev-parse", f"{a.base}^{{commit}}")
        moved = list(dict.fromkeys(git(self.wt, "diff", "--name-only", "--no-renames", f"{self.since}..{self.head}").splitlines() + more))
        self.paths = a.fix_path or (moved if more else None)
        if fresh or any(p.rpartition("/")[2] in ta.MANIFESTS for p in moved):
            self.setup(self.wt)
        paths = a.fix_path or moved
        whole = git(self.wt, "diff", "--name-only", "--no-renames", f"{a.base}..{self.head}").splitlines()
        if not whole:
            raise Agent("the diff is empty")
        self.files = set(ta.files_at(self.wt, self.head))
        self.packages = ta.packages_in(self.files)
        lost = git(self.wt, "log", "--no-merges", "--diff-filter=D", "--no-renames", "--format=", "--name-only", f"{a.base}..{self.head}").splitlines()
        self.moved = moved
        self.gone = {p for p in [*lost, *moved, *whole] if p and p not in self.files and ta.is_test(p)}
        if last and last.head == self.head:  # what passed on this very commit is not run again
            self.lines = list(last.lines)
            self.done = {re.match(r"- (`+)(.+?)\1: exit", x).group(2): 0 for x in last.lines}
        bars = "NONE" if ta.no_code(self.config, (paths or whole) if a.kind == "FIX" else whole) and not (last and last.failed) else "AFFECTED"
        targets = self.targets(paths, last) if bars != "NONE" else []
        if a.merge_only:  # the review starts on this head; the same call without the flag runs the rest
            print(f"INTEGRATE: MERGED  HEAD: {self.head}  BARS: {bars}  TARGETS: {', '.join(n for n, c in targets if not c.startswith('#')) or 'NIL'}")
            return 0
        self.order_files, before = {}, []
        for name, _, tip in self.merged:
            self.order_files[name] = set(git(self.wt, "log", "--no-merges", "--format=", "--name-only", "--no-renames", f"{a.base}..{tip}", *before).splitlines())
            before.append(f"^{tip}")
        for wo in [] if self.merged else sorted(self.d.glob("wo-*.md")):  # a fix after a rebase: no branch to read
            scope = re.search(r"^- IN:(.*?)(?=^- [A-Z]+:|^## |\Z)", self.order_text(wo.stem), re.M | re.S)
            self.order_files[wo.stem.upper()] = {p for p in self.files if scope and re.search(rf"(?<![\w./-]){re.escape(p)}(?![\w/-])", scope.group(1))}
        try:
            if bars != "NONE":
                self.run_tests(last, a.extra if a.kind == "LAST" else [])
                self.checks(paths)
                if not self.lines and not self.returned:  # nothing new to test: this head still gets its checks
                    self.checks(whole)
                for name, line in targets:
                    if line.startswith("#"):
                        self.notes.append(f"{name}: {line}")
                    else:
                        self.run(line, ta.tests_in(line, self.files), "target")
        finally:
            self.drop_base_tree()
        if git(self.wt, "rev-parse", "HEAD") != self.head or git(self.wt, "status", "--porcelain", "--untracked-files=no"):
            raise Agent("a command changed the tree")
        if bars != "NONE" and not self.lines:
            raise Agent("no command ran on a code diff")
        if last:
            ran = " ".join(self.done)
            self.notes += [n for n in last.notes if not (n.startswith("NOT RUN: ") and n[9:].split(": ")[0].strip("`") in ran)]
        return self.report(bars, sorted({ta.package_of(p, self.packages) or "." for p in paths or whole}))

    def report(self, bars, packages):
        a = self.a
        self.notes = list(dict.fromkeys(self.notes))
        orders = ", ".join(f"report-{n.partition('-')[2]}.md" for n, _, _ in self.merged) or "NIL"
        result = "FAIL" if self.returned else "PASS"
        what = "NONE: no code paths (docs only)" if bars == "NONE" else f"AFFECTED ({a.kind}): {', '.join(packages)}"
        L = [f"# Integration Report: {self.d.name}", f"Inputs: {orders} · Issued by: tempo_integrate.py", "",
             "## 1 Branch", f"- Integration branch: {a.task_branch}", f"- Base: {a.base_branch} at {a.base}", f"- Head: {self.head}", f"- Tested since: {self.since}", "",
             "## 2 Merged orders", *([f"- {n}: {b} merged at {tip}" for n, b, tip in self.merged] or ["- NIL"]), "",
             "## 3 Conflicts", *([f"- {x}" for x in self.edits] or ["- NIL"]), "",
             "## 4 Verification", f"- Bars: {what}"]
        L += self.lines or ["- NIL: no command runs on a diff with no code"]
        L += [f"- {plain(n)}" for n in self.notes]
        L += ["", "## 5 Result", result, "", "## 6 Returned to build", *([plain(f"- {o}: {t}: {why} (run {i})") for o, t, why, i in self.returned] or ["- NIL"])]
        out = self.d / "integration.md"
        if bars == "NONE" and a.kind == "FIX":
            taken = [int(m.group(1)) for p in self.d.glob("integration-docs-*.md") if (m := re.search(r"-(\d+)\.md$", p.name))]
            out = self.d / f"integration-docs-{max(taken, default=0) + 1}.md"
        old = out.read_text(encoding="utf-8") if out.exists() else None
        out.write_text("\n".join(L) + "\n", encoding="utf-8")
        r = subprocess.run([sys.executable, str(CHECK), str(out)], capture_output=True, text=True, encoding="utf-8")
        if r.returncode:  # never leave a report the checker refuses, nor lose the one before it
            out.unlink() if old is None else out.write_text(old, encoding="utf-8")
            raise Agent(f"the report failed its check: {(r.stdout.strip() or r.stderr.strip()).splitlines()[0]}")
        print(f"INTEGRATE: DONE  REPORT: {out}\nRESULT: {result}  HEAD: {self.head}  BARS: {bars}")
        print("".join([f"RETURNED: {o} ({t})\n" for o, t, _, _ in self.returned] + [f"NOTE: {n}\n" for n in self.notes]), end="")
        return 1 if self.returned else 0


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    for name in ("--cfg", "--repo", "--worktree", "--task-branch", "--base", "--base-branch"):
        p.add_argument(name, required=True)
    p.add_argument("--kind", required=True, choices=["WAVE", "LAST", "FIX", "REBASE"])
    p.add_argument("--onto")
    p.add_argument("--start")
    for name in ("--fix-path", "--order", "--adr", "--extra", "--repro", "--commit-arg", "--place"):
        p.add_argument(name, action="append", default=[])
    p.add_argument("--docs")
    p.add_argument("--home")
    p.add_argument("--message", default="{type}: {summary}")
    p.add_argument("--critical", action="store_true")
    p.add_argument("--merge-only", action="store_true")
    a = p.parse_args(argv)
    if any(not re.fullmatch(r"WO-\d+=\S+", x) for x in a.order):
        p.error("--order takes WO-NN=<branch>")
    if (a.kind == "REBASE") != bool(a.onto):
        p.error("--kind REBASE and --onto go together")
    if any(not re.fullmatch(r".+=(WO-\d+|BASE)", x) for x in a.place):
        p.error("--place takes '<test or command>=WO-NN' or '=BASE'")
    if not tempo_state.is_task(a.dir):
        p.error(f"{a.dir} is not a task folder")
    tempo_state.read(a.dir)  # is_task is true for a folder that is not imported: reading it ends the command
    it = Integrate(a)
    try:
        return it.rebase() if a.onto else it.go()
    except (Agent, ta.Fail, RuntimeError) as e:  # RuntimeError: git, in tempo_base.py
        print(f"{'REBASE' if a.onto else 'INTEGRATE'}: AGENT | {e}{it.bases}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
