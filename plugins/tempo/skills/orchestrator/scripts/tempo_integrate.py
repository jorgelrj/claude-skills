#!/usr/bin/env python3
"""TEMPO integrate: the simple integrate as a script. One order, or a chain where each branch holds the one before it.

  tempo_integrate.py <task dir> --kind WAVE|LAST|FIX --cfg CMD --repo R --worktree W --task-branch B
        --base SHA --base-branch NAME [--start REF] [--previous SHA] [--fix-path P ...] --order WO-NN=<branch> [...]
        [--critical] [--full-done] [--adr FOLDER ...] [--extra CMD ...]

  --start       where to create the task branch when it does not exist (default --base; bug flow: the repro branch)
  --previous    the previous integrated head (default --base)
  --fix-path    FIX after a REBASE or UPDATE: the files of the round's own fix commits
  --order       the orders to take in, in dependency order; none: the task branch already holds them
  --critical    the state shows Critical
  --full-done   an integration report of this task already reads Bars: FULL
  --adr         an ADR folder of the docs line (repo-relative); a diff that touches one goes to the agent
  --extra       a command the standing decisions add at LAST

It fast-forwards the task branch in the integration worktree (made and set up when missing), asks `<cfg> bars` and
`<cfg> targets`, runs every command through tempo_run.py in that worktree, and writes integration.md
(integration-docs-<n>.md for a FIX with no code), checked with check_doc.py:
  NONE            nothing
  WAVE, FIX       each order's §5 commands; then what they leave out: ALWAYS files, mirror tests of changed files,
                  the typecheck, lint
  LAST            the same, then each touched package's whole test folder, and --extra
  NARROW          plus build (not at WAVE) and the target lines
  FULL            the full test command, build, lint and the target lines, instead of all of the above
With --merge-only it stops once the orders are taken in, bars and targets known and no command run (orchestrator
3.9.1), and prints
  INTEGRATE: MERGED  HEAD: <hash>  BARS: <bars>  TARGETS: <names|NIL>    exit 0
Else it prints
  INTEGRATE: DONE  REPORT: <path>
  RESULT: PASS  HEAD: <hash>  BARS: <bars>            exit 0
or, for anything it does not decide itself,
  INTEGRATE: AGENT | <reason>                          exit 3: call the integrator agent, it starts over
The reasons: a branch that is no fast-forward, a dirty or half-merged worktree, a red command, an advisory target,
an ADR or a keep-out path in the diff, a test it cannot aim test-one at, a §5 line that is not one command, a typecheck
or lint no order ran and it cannot fill, a scoped build, a code diff no command ran on. It never resolves, skips or judges anything,
and never writes a FAIL report. The task branch may already be fast-forwarded then; the agent goes on from there.
Exit 2: usage. Standard library only.
"""
import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_os  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
CHECK = HERE.parents[1] / "document-standard" / "scripts" / "check_doc.py"
# as tempo_config.py's TEST_GLOBS and PACKAGE_MARKERS, which need its yaml import (test_integrate.py compares them)
TEST_NAMES = ["*_test.*", "*.test.*", "*.spec.*", "test_*.py", "*Test.java", "*Test.kt"]
MARKERS = ["pubspec.yaml", "package.json", "go.mod", "Cargo.toml", "pyproject.toml", "pom.xml", "build.gradle", "build.gradle.kts"]
MANIFESTS = set(MARKERS) | {"pubspec.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb",
                            "Cargo.lock", "go.sum", "uv.lock", "poetry.lock", "requirements.txt", "Gemfile.lock"}


class Agent(Exception):
    """The integrator agent has to do this one."""


def git(wt, *args, ok=False):
    r = subprocess.run(["git", "-C", str(wt), "-c", "core.quotePath=false", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode and not ok:
        raise Agent(f"git {args[0]}: {(r.stderr.strip() or 'failed').splitlines()[-1]}")
    return None if r.returncode else r.stdout.strip()


def is_test(path):
    return any(Path(path).match(g) for g in TEST_NAMES)


def package_of(path, files):
    """The deepest folder with a package file that holds path ('' for the root)."""
    roots = {f.rpartition("/")[0] for f in files if f.rpartition("/")[2] in MARKERS}
    return max((r for r in roots if r and path.startswith(r + "/")), key=len, default="")


def mirrors(path, files):
    """The tests named after a source file, in its package: foo_test, test_foo, foo.test, FooTest, foo_<area>_test."""
    stem = path.rpartition("/")[2].split(".")[0]
    pkg, out = package_of(path, files), []
    sources = {f.rpartition("/")[2].split(".")[0] for f in files if not is_test(f)}
    for f in files:
        if not is_test(f) or package_of(f, files) != pkg:
            continue
        name = f.rpartition("/")[2].split(".")[0]
        area = name[:-5] if name.endswith("_test") else name[5:] if name.startswith("test_") else None
        if name in (stem, f"{stem}Test") or area == stem or (area and area.startswith(stem + "_") and area not in sources):
            out.append(f)
    return out


def order_commands(text):
    """(the commands of a Work Order's §5, its CI lines). LIVE lines are the builder's and QA's."""
    part = re.search(r"^## 5 .*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not part:
        raise Agent("an order with no §5")
    cmds, ci, prose = [], [], False  # prose: under a LIVE or CI line, whose indented lines run nothing here
    for line in part.group(1).splitlines():
        if not line.strip() or (prose and re.match(r"\s+[^-*\s]", line)):
            continue
        prose = bool(re.match(r"\s*[-*]\s+(LIVE|CI)\b", line))
        spans = re.findall(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", line)
        if m := re.match(r"\s*[-*]\s+CI\b:?\s*(.*)", line):
            ci.append(m.group(1))
        elif prose or re.match(r"\s*[-*]\s+NIL\b", line):
            continue
        elif len(spans) == 1 and re.match(r"\s*[-*]\s+(?:SLOW\s+)?`", line):
            cmds.append(spans[0][1].strip())
        else:  # none or two commands, a numbered line, a fence
            raise Agent(f"a §5 line that is not one command: {line.strip()[:80]}")
    return cmds, ci


def bare(cmd):
    """A command without the env prefix `tempo_config.py cmd` prints."""
    return re.sub(r"^\s*export\s[^;]*;\s*", "", cmd)


def covers(templates, cmds, packages):
    """True when the orders ran one of these config commands: as it is, or filled for every touched package."""
    for t in filter(None, templates):
        rx = "".join(r"(\S+)" if i % 2 else re.escape(x) for i, x in enumerate(re.split(r"(\{\w+\})", bare(t))))
        hits = [m for c in cmds if (m := re.fullmatch(rx, bare(c)))]
        if hits and ("{" not in t or {p or "." for p in packages} <= {g.strip("'\"") for m in hits for g in m.groups()}):
            return True
    return False


def learn_form(test_one, cmds, wt, packages):
    """How test-one takes a test file, read off an order's own command: f(package, path) -> command, or None."""
    spots = re.findall(r"\{(\w+)\}", test_one or "")
    if sum(s in ("pattern", "tests") for s in spots) != 1 or set(spots) - {"pattern", "tests", "package"}:
        return None
    rx = "".join((r"(?P<package>\S+)" if spots[:i // 2].count("package") == 0 else r"(?P=package)") if x == "package" and i % 2
                 else r"(?P<files>.+)" if i % 2 else re.escape(x) for i, x in enumerate(re.split(r"\{(\w+)\}", test_one)))
    for cmd in cmds:
        m = re.fullmatch(rx, cmd)
        if not m:
            continue
        try:
            words = [w for w in shlex.split(m.group("files")) if not w.startswith("-")]
        except ValueError:
            continue
        for pkg in [m.group("package").strip("'\"")] if "package" in spots else ["", *packages]:
            if words and all((Path(wt) / pkg / w).is_file() for w in words):
                in_package = "package" in spots

                def fill(package, path, in_package=in_package):
                    rel = path[len(package) + 1:] if in_package and package else path
                    return re.sub(r"\{(\w+)\}", lambda s: shlex.quote(package or ".") if s.group(1) == "package" else shlex.quote(rel), test_one)
                return fill if in_package or pkg == "" else None
    return None


class Integrate:
    def __init__(self, a):
        self.a, self.d, self.wt = a, Path(a.dir).resolve(), Path(a.worktree).resolve()
        self.runs = []

    def cfg(self, *args):
        r = subprocess.run([*tempo_os.split(self.a.cfg), *args, "--repo", self.a.repo], capture_output=True, text=True, encoding="utf-8")
        if r.returncode and not r.stderr.startswith("NIL"):
            raise Agent(f"config {args[0]}: {(r.stderr.strip() or r.stdout.strip() or 'failed').splitlines()[-1]}")
        return None if r.returncode else r.stdout.strip()

    def run(self, cmd, heavy=False):
        """One command through tempo_run.py, evidence kept. A kill from outside is run again once."""
        if any(cmd == r[0] for r in self.runs):
            return
        for attempt in (1, 2):
            r = subprocess.run([sys.executable, str(HERE / "tempo_run.py"), "--task", str(self.d), "--in", str(self.wt), *(["--heavy"] if heavy else []),
                                "--max", "0", "--", cmd], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
            if not r.stdout.startswith("KILLED:"):
                break
        tree = re.search(r"^TREE: (\S+) (clean|dirty)\s+AT: (.+)$", r.stdout, re.M)
        log = re.search(r"^RUN: .*LOG: (.+)$", r.stdout, re.M)
        run_id = Path(log.group(1)).parent.name if log else "?"
        if r.returncode:
            raise Agent(f"exit {r.returncode}: {cmd}  LOG: {log.group(1) if log else 'NIL'}")
        if not tree or Path(tree.group(3)).resolve() != self.wt:
            raise Agent(f"no TREE line for the worktree: {cmd}")
        self.runs.append((cmd, run_id, f"TREE {tree.group(1)} {tree.group(2)} AT {tree.group(3)}"))

    def setup(self):
        steps = self.cfg("setup", "--worktree", str(self.wt)) or ""
        for step in steps.splitlines():
            if step.strip() and not step.startswith("#"):
                r = subprocess.run(tempo_os.shell(step), cwd=self.wt, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                if r.returncode:
                    raise Agent(f"worktree setup failed: {step[:80]}: {(r.stderr.strip() or 'no output').splitlines()[-1]}")

    def take_in(self):
        """Fast-forward the task branch over the orders. Every check comes before the first change."""
        a = self.a
        branch = f"refs/heads/{a.task_branch}"
        at = git(a.repo, "rev-parse", "-q", "--verify", branch, ok=True)
        head = start = at or git(a.repo, "rev-parse", f"{a.start or a.base}^{{commit}}")
        merged = []
        for spec in a.order:
            name, _, order = spec.partition("=")
            tip = git(a.repo, "rev-parse", "-q", "--verify", f"refs/heads/{order}", ok=True)
            if not tip:
                raise Agent(f"no branch {order}")
            if git(a.repo, "merge-base", "--is-ancestor", tip, head, ok=True) is None:
                if git(a.repo, "merge-base", "--is-ancestor", head, tip, ok=True) is None:
                    raise Agent(f"{name}: {order} is no fast-forward of {a.task_branch}")
                head = tip
            merged.append((name, order, tip))
        if git(a.repo, "merge-base", "--is-ancestor", a.base, head, ok=True) is None:
            raise Agent(f"{a.task_branch} does not hold the base {a.base}")
        fresh = not self.wt.exists()
        if not fresh:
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
        before = git(self.wt, "rev-parse", "HEAD")
        if head != before:
            git(self.wt, "merge", "-q", "--ff-only", head)
        # from the last integrate, not from `before`: the orchestrator fast-forwards this worktree itself in a chain
        moved = git(self.wt, "diff", "--name-only", f"{a.previous or a.base}..{head}").splitlines()
        if fresh or any(p.rpartition("/")[2] in MANIFESTS for p in moved):
            self.setup()
        return head, merged

    def check_paths(self, paths):
        keep = json.loads(self.cfg("resolve", "--format", "json") or "{}")
        keep = (keep.get("config") or {}).get("worktree") or {}
        for p in paths:
            for k in [*(keep.get("link") or []), *(keep.get("copy") or [])]:
                if p == k.rstrip("/") or p.startswith(k.rstrip("/") + "/"):
                    raise Agent(f"keep-out path in the diff: {p}")
            for folder in self.a.adr:
                if p.startswith(folder.strip("/") + "/"):
                    raise Agent(f"an ADR folder changed: {p}")

    def targets(self, paths, bars, why):
        a = self.a
        if bars in ("NONE", "LOCAL"):
            return []
        flags = {"LAST": ["--final"], "FIX": ["--fix"]}.get(a.kind, [])
        flags += ["--critical"] if bars == "FULL" or ("DEFERRED:" in why and a.kind == "LAST") else []
        flags += ["--scoped-only"] if "gates.full_bars is verify" in why else []
        out = []
        for line in (self.cfg("targets", "--ref", a.task_branch, "--paths", *paths, *flags) or "").splitlines():
            name, _, rest = line.partition("\t")
            cmd, _, mark = rest.partition("\t")
            if not cmd:
                continue
            if mark == "advisory" and not cmd.startswith("#"):
                raise Agent(f"advisory target {name}: its failures need the base compare")
            out.append((name, cmd))
        return out

    def targeted(self, merged, paths, always, slow, files):
        """The orders' own commands, then test-one on what they leave out."""
        a, cmds, ci = self.a, [], []
        for name, _, _ in merged:
            more, lines = order_commands((self.d / f"{name.lower()}.md").read_text(encoding="utf-8"))
            cmds += more
            ci += lines
        says = lambda word, c: re.search(rf"(?<![\w./-]){re.escape(word)}(?![\w-])", c)

        def named(p):  # by its whole path, or from its package in a command that names the package
            pkg = package_of(p, files)
            if not pkg:  # a root file: the same path in a command that runs elsewhere, or names a package, is another file
                away = r"(?:^|[\s;&(])(?:cd|pushd)\s|\s(?:-C|--filter|--prefix|--cwd|--dir)\b"
                return any(says(p, c) and not re.search(away, c) and not any(says(q, c) for q in packages) for c in cmds + ci)
            return any(says(p, c) or (pkg and says(pkg, c) and says(p[len(pkg) + 1:], c)) for c in cmds + ci)
        packages = sorted({package_of(p, files) for p in files} - {""})
        gone = lambda p: p not in files
        want = [p for p in always]
        for p in paths:
            want += [] if gone(p) else [p] if is_test(p) else mirrors(p, files)
        left = [p for p in dict.fromkeys(want) if not named(p) and (p in always or p not in slow)]
        form = learn_form(self.cfg("cmd", "test_one"), cmds, self.wt, packages)
        if left and not form:
            raise Agent(f"no order's command shows how test-one takes a file, and none runs {left[0]}")
        for p in left:
            cmds.append(form(package_of(p, files), p))
        for c in cmds:
            self.run(c)
        return ci, form, cmds

    def checks(self, cmds, packages, wanted):
        """Lint, and the typecheck or build, when the orders' commands did not run them."""
        for names in wanted:
            lines = [self.cfg("cmd", n) for n in names]
            if not any(lines) or covers(lines, cmds, packages):
                continue
            if not lines[0] or "{" in lines[0]:
                raise Agent(f"no order runs {names[0]} for every touched package")
            self.run(lines[0])

    def folders(self, paths, files, form):
        """Each touched package's one test folder, whole."""
        for pkg in sorted({package_of(p, files) for p in paths}):
            tests = [p for p in files if is_test(p) and package_of(p, files) == pkg]
            if not tests:
                continue
            tops = {p[len(pkg) + 1 if pkg else 0:].split("/")[0] for p in tests}
            if len(tops) != 1 or not form or not next(iter(tops)) in ("test", "tests"):
                raise Agent(f"no single test folder to run whole in package {pkg or '.'}")
            self.run(form(pkg, f"{pkg}/{next(iter(tops))}" if pkg else next(iter(tops))))

    def go(self):
        a = self.a
        head, merged = self.take_in()
        previous = a.previous or a.base
        whole = git(self.wt, "diff", "--name-only", f"{a.base}..{head}").splitlines()
        self.check_paths(whole)
        paths = (a.fix_path or git(self.wt, "diff", "--name-only", f"{previous}..{head}").splitlines()) if a.kind != "LAST" else whole
        if not paths:
            raise Agent("the diff is empty")
        final = ["--final"] if a.kind == "LAST" or (a.kind == "FIX" and not a.full_done) else []
        why = self.cfg("bars", "--paths", *(paths if a.kind == "FIX" else whole), *(["--critical"] if a.critical else []), *final) or ""
        m = re.match(r"BARS: (NONE|LOCAL|NARROW|FULL)", why)
        if not m:
            raise Agent("the config printed no bars")
        bars = m.group(1)
        always, slow = (re.findall(rf"^{w}: (.+)$", why, re.M) for w in ("ALWAYS", "SLOW"))
        targets = self.targets(paths, bars, why)
        if a.merge_only:  # the review starts on this head; the same call without the flag runs the bars
            names = ", ".join(n for n, c in targets if not c.startswith("#")) or "NIL"
            print(f"INTEGRATE: MERGED  HEAD: {head}  BARS: {bars}  TARGETS: {names}")
            return 0
        files = set(git(self.wt, "ls-files").splitlines())
        tests_only = a.kind == "FIX" and all(is_test(p) for p in paths)
        ci = []
        cmd = {n: self.cfg("cmd", n) for n in ("test", "build", "lint")} if bars in ("NARROW", "FULL") else {}
        if bars == "FULL":
            if not cmd["test"]:
                raise Agent("FULL bars and no commands.test")
            self.run(cmd["test"], heavy=True)
        elif bars != "NONE":
            if not merged and a.kind != "FIX":
                raise Agent("no order given")
            if not merged:
                raise Agent("a FIX with no order: its targeted set needs the agent")
            if bars == "NARROW" and a.kind != "WAVE" and not tests_only and self.cfg("cmd", "build_scoped"):
                raise Agent("a scoped build needs the packages that depend on this change")
            ci, form, cmds = self.targeted(merged, paths, always, slow, files)
            typecheck = self.cfg("cmd", "typecheck")
            builds = bars == "NARROW" and a.kind != "WAVE" and not tests_only and self.cfg("cmd", "build")  # then for the typecheck
            wanted = [] if builds else [("typecheck",)] if typecheck else [("build", "build_scoped")] if bars == "NARROW" else []
            code = [p for p in paths if not p.endswith((".md", ".png", ".jpg", ".svg"))]  # no typecheck or lint reads these
            self.checks(cmds, {package_of(p, files) for p in code}, wanted + ([] if tests_only else [("lint", "lint_scoped")]))
            if a.kind == "LAST":
                self.folders(paths, files, form)
                for extra in a.extra:
                    self.run(extra)
        if (bars == "FULL" or (bars == "NARROW" and a.kind != "WAVE")) and not tests_only:
            for name in ("build", "lint") if bars == "FULL" else ("build",):
                if cmd[name]:
                    self.run(cmd[name], heavy=name == "build")
        notes = []
        for name, line in targets if not tests_only else []:
            if line.startswith("#"):
                notes.append(f"- {name}: {line}")
            else:
                self.run(line, heavy=True)
        if git(self.wt, "rev-parse", "HEAD") != head or git(self.wt, "status", "--porcelain", "--untracked-files=no"):
            raise Agent("a command changed the tree")
        if bars != "NONE" and not self.runs:
            raise Agent("no command ran on a code diff")
        packages = ", ".join(sorted({package_of(p, files) or "." for p in paths}))
        return self.report(head, merged, bars, why.splitlines()[0], packages, notes + [f"- CI: {x}" for x in ci])

    def report(self, head, merged, bars, why, packages, notes):
        a = self.a
        label = {"NONE": why.partition("WHY: ")[2], "LOCAL": packages, "NARROW": packages, "FULL": packages}[bars]
        kind = " (fix: targeted)" if a.kind == "FIX" and bars in ("LOCAL", "NARROW") else " + whole packages" if a.kind == "LAST" and bars == "LOCAL" else ""
        orders = ", ".join(f"report-{n.partition('-')[2]}.md" for n, _, _ in merged) or "NIL"
        L = [f"# Integration Report: {self.d.name}", f"Inputs: {orders} · Issued by: tempo_integrate.py", "",
             "## 1 Branch", f"- Integration branch: {a.task_branch}", f"- Base: {a.base_branch} at {a.base}", "",
             "## 2 Merged orders", *([f"- {n}: {b} merged at {tip}" for n, b, tip in merged] or ["- NIL"]), "",
             "## 3 Conflicts", "- NIL", "",
             "## 4 Verification", f"- Bars: {bars}{kind}: {label}"]
        L += [f"- `{c}`: exit 0, run {i}, {t}" for c, i, t in self.runs] or ["- NIL: no command runs on a diff with no code"]
        L += [*notes, "", "## 5 Result", "PASS", "", "## 6 Returned to build", "- NIL"]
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
        print(f"INTEGRATE: DONE  REPORT: {out}\nRESULT: PASS  HEAD: {head}  BARS: {bars}")
        return 0


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    for name in ("--cfg", "--repo", "--worktree", "--task-branch", "--base", "--base-branch"):
        p.add_argument(name, required=True)
    p.add_argument("--kind", required=True, choices=["WAVE", "LAST", "FIX"])
    p.add_argument("--start")
    p.add_argument("--previous")
    for name in ("--fix-path", "--order", "--adr", "--extra"):
        p.add_argument(name, action="append", default=[])
    p.add_argument("--critical", action="store_true")
    p.add_argument("--full-done", action="store_true")
    p.add_argument("--merge-only", action="store_true")
    a = p.parse_args(argv)
    if any(not re.fullmatch(r"WO-\d+=\S+", x) for x in a.order):
        p.error("--order takes WO-NN=<branch>")
    if not tempo_state.is_task(a.dir):
        p.error(f"{a.dir} is not a task folder")
    tempo_state.read(a.dir)  # is_task is true for a folder that is not imported: reading it ends the command
    try:
        return Integrate(a).go()
    except Agent as e:
        print(f"INTEGRATE: AGENT | {e}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
