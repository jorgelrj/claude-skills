#!/usr/bin/env python3
"""TEMPO criteria: check the acceptance criteria a command can prove, and write the QA report, with no agent.

  tempo_criteria.py <task dir> --repo R --worktree W --head H --out qa-r<N>.md

It reads the criteria of spec.md or repro.md and of the Work Orders (for a tag in several, the line with a `Check:` wins):
  Live: NONE (<class>: ...)   runs its `Test:` command, or the Work Order §5 command that runs the test it names
  Live: CLI, Live: API        runs the one command the criterion gives, `Check: <command> · Expect: <text or status>`
Expect holds an exit code (`exit 2`), an HTTP status (`201`; the command then prints the response head, `curl -sS -i`) and
texts in backticks or quotes the output must hold; an Expect with none of these is one text. A command must exit 0 unless
Expect names another code. For API it starts the config's one api surface, and what that needs, through tempo_procs.py, and
stops it after; it leaves to the QA agent an address that answers already and a docker stack or an emulator.
Every command runs in W, at the clean commit H, through tempo_run.py: a test that passed on that commit is not run again.
A failure is run a second time. Each output is saved as qa/AC-n.txt (API: qa/AC-n.http.txt); from round 2 on, the evidence of
the round before moves to qa/r<N-1>/ first.
What it cannot run is BLOCKED, never PASS, and stays for the QA agent, which writes over those lines in the same report: a
screen, a `Design:` line, a live criterion with no `Check:`, a test that names no command, a run that tested nothing.
The Done-when steps are filled from the map in §1 of spec.md or §2 of the first Work Order. Prints
  AC-n: PASS|FAIL|BLOCKED | <why>
  QA: <file>  RESULT: PASS|FAIL  CHECK: PASS|FAIL       CHECK is the document checker's; its findings come before
  LEFT: AC-n, AC-m                                      only when the QA agent has these to do
Exit 0 PASS, 1 a criterion or step failed, 3 nothing failed and some are LEFT, 2 a usage error, a worktree that is not
clean at H, or a report the checker refuses. Standard library only, plus git.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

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
NO_TEST = re.compile(r"\bRan 0 tests\b|\bno tests? (?:to run|ran|found|were found|collected)\b|\bcollected 0 items\b|\b0 (?:passing|tests)\b", re.I)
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
    out = {}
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
            if t not in out or ("Check:" in text and "Check:" not in out[t]):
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
    """(command, expected) of `Check: <command> · Expect: <text or status>`."""
    m = re.search(r"\bCheck:\s*(?:(`+)(.+?)\1|(.+?))\s*·\s*Expect:\s*(.*?)(?=\s*·\s*Evidence:|\s+(?:Design|Cost):|\s*$)", text)
    return ((m[2] or m[3]).strip(), m[4].strip()) if m else (None, "")


def expected(words):
    """(exit code, HTTP status or None, [texts]) of an Expect."""
    spans = [a or b for a, b in re.findall(r"`([^`]+)`|\"([^\"]+)\"", words)]
    rest = re.sub(r"`[^`]+`|\"[^\"]+\"", " ", words)
    code, status = re.search(r"\bexit(?: code)?\s+(\d+)\b", rest), re.search(r"(?<!exit )(?<!code )(?<![\w.])([1-5]\d\d)(?![\w.]\w)", rest)
    if not spans and not code and not status:
        spans = [words.rstrip(".").strip()] if words.strip(" .") else []
    return int(code[1]) if code else 0, status[1] if status else None, spans


# ---------- running ----------

class Checks:
    def __init__(self, a, d):
        self.a, self.d, self.wt = a, d, Path(a.worktree).resolve()
        self.files = set(git(self.wt, "ls-files").splitlines())
        self.up, self.env, self.seed = None, [], None  # the api surface: None not tried, "" up, else why it is not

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
        if len(words) > 1 and words[0] != "test" and (ta.runner(words)[1] is not None or shutil.which(words[0]) or (self.wt / words[0]).is_file()):
            if why := ta.not_runnable(cmd, None, self.files):
                raise Blocked(f"its test command cannot run: {why}")
            return cmd
        name = re.split(r"[\s(]", cmd)[0].strip("`\"'") if cmd else ""
        last = re.split(r"::|[./#]", name)[-1] if not re.search(r"\.\w+$", name) or "::" in name else name
        for p in orders(self.d) if last else []:
            for _, kind, line in ta.order_lines(read(p)):
                if kind in ("RUN", "SLOW") and (last in line or any(last in read(self.wt / f) for f in ta.tests_in(line, self.files))):
                    return line
        raise Blocked("it names no command, and no Work Order §5 command runs that test")

    def surface(self, cmd):
        """Start what an API check calls, once. Raises Blocked when it cannot."""
        if self.up is None:
            try:
                self.up = self.start(cmd) or ""
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                self.up = f"the config's qa surfaces cannot be read ({type(e).__name__})"
        if self.up:
            raise Blocked(self.up)

    def start(self, cmd):
        """Why the service is not up, or None."""
        qa = json.loads(tempo_procs.cfg(self.a.repo, "qa"))
        by = {s["name"]: s for s in qa.get("surfaces") or []}
        apis = [s for s in by.values() if s["kind"] == "api"]
        named = [s for s in apis if s.get("url") and s["url"] in cmd]
        if len(named or apis) != 1 or qa.get("live") is False:
            return "the config offers no single api surface for it (qa.surfaces)"
        chain, todo = [], [(named or apis)[0]]
        while todo:
            s = todo.pop()
            chain = [s, *(x for x in chain if x is not s)]
            todo += [by[n] for n in s.get("needs") or [] if n in by]
        if shared := next((s for s in chain if SHARED.search(s["start"])), None):
            return f"surface {shared['name']} is a stack or a device another task may share"
        where, name = str(self.wt), re.sub(r"[^a-z0-9]+", "_", self.wt.name.lower()).strip("_")  # as worktree.setup fills it
        fill = lambda x: x.replace("{worktree}", name)  # noqa: E731

        def ready(s):
            return subprocess.run(tempo_os.command([fill(s["health"])]), cwd=where, stdin=subprocess.DEVNULL, capture_output=True, timeout=30).returncode == 0

        for s in chain:
            if s.get("health") and ready(s):
                return f"something else already answers for surface {s['name']}"
        for s in chain:
            args = [x for k in ("ready", "stop") if s.get(k) for x in (f"--{k}", fill(s[k]))]
            r = subprocess.run([sys.executable, str(HERE / "tempo_procs.py"), "start", "--task", str(self.d), "--label", s["name"], "--cwd", where,
                                *args, "--", fill(s["start"])], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
            self.env.append((s["name"], fill(s["start"])))
            if r.returncode:
                return f"surface {s['name']} did not start: {((r.stdout + r.stderr).strip() or 'no output').splitlines()[0][:200]}"
            for left in range(60, 0, -1) if s.get("health") else ():
                if ready(s):
                    break
                if left == 1:
                    return f"surface {s['name']} does not answer its health check"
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
        steps = "none"
        try:
            if re.search(r"\sDesign:\s*(?!NIL\b)\S", text):
                raise Blocked("it is compared with a design frame")
            if method in ("LIVE-WEB", "LIVE-MOBILE"):
                raise Blocked("its surface is a screen")
            if not kind and not re.match(r"(API|CLI)\b", live):
                raise Blocked("its Live line names no surface and no class")
            if kind:
                cmd, want = self.test_command(part(text, "Test")), (0, None, [])
            else:
                cmd, words = check_line(text)
                want = expected(words)
                if not cmd or not words:
                    raise Blocked("it gives no `Check: <command> · Expect: <text or status>`")
                if why := ta.not_runnable(cmd, None, self.files):
                    raise Blocked(f"its Check cannot run: {why}")
            tick = "``" if "`" in cmd else "`"
            steps = f"{tick}{cmd}{tick} in the integrated tree"
            if method == "LIVE-API":
                self.surface(cmd)
            said, saved, run = self.once(cmd, want, kind)
            again = ""
            if said:
                second, more, run = self.once(cmd, want, kind)
                saved += "\n\n# second run\n" + more
                again = ". Reproduced: 2/2" if second else ". Reproduced: 1/2 INTERMITTENT"
        except Blocked as e:
            return "BLOCKED", f"- {tag}: BLOCKED. Method: {method}. Steps: {steps}. Observed: not checked by the script, {e}. Evidence: NIL. Supporting: NIL", str(e)
        name = f"qa/{tag}.{'http.txt' if method == 'LIVE-API' else 'txt'}"
        (self.d / name).write_text(f"$ {cmd}\n# {run}\n{saved}", encoding="utf-8")
        seen = said or ("the test passes" if kind else "; ".join([f"exit {want[0]}", *([f"HTTP {want[1]}"] if want[1] else []), *(f"the output holds `{flat(x)}`" for x in want[2])]))
        return ("FAIL" if said else "PASS",
                f"- {tag}: {'FAIL' if said else 'PASS'}. Method: {method}. Steps: {steps}. Observed: {seen}. Evidence: {name}, {run}. Supporting: NIL{again}", seen)

    def once(self, cmd, want, kind):
        """(what is wrong, or '', the output, the run) of one run."""
        code, out, run = self.execute(cmd)
        if code in (124, 126, 127) and code != want[0]:
            raise Blocked(f"the command {'timed out' if code == 124 else 'cannot start here'} (exit {code}, {run})")
        kept = out if len(out) <= KEPT else out[:KEPT // 2] + "\n... cut ...\n" + out[-KEPT // 2:]
        if kind and not code and NO_TEST.search(out):
            raise Blocked(f"the command ran no test ({run})")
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

def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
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
    out = []
    for dw, line in steps.items():
        by = re.findall(r"AC-\d+", entries.get(dw, ""))
        answer = re.search(r"NOT BUILT:.*\(Jorge,\s*([QD]-\d+)\)", line)
        if answer:
            out.append((dw, "NOT BUILT", f"Jorge's answer {answer[1]}", "the step is set aside, nothing was built for it"))
        elif by:
            left = [t for t in by if results.get(t) != "PASS"]
            state = "PASS" if not left else "FAIL" if any(results.get(t) == "FAIL" or t not in results for t in left) else "BLOCKED"
            out.append((dw, state, ", ".join(by), "its criteria pass" if not left else f"{', '.join(left)} not passed"))
        elif entries.get(dw) and not re.match(r"(?:NIL|NOT BUILT)\b", entries[dw]):
            out.append((dw, "STAGE", entries[dw].replace(". ", ", "), "a later stage does it"))
        else:
            out.append((dw, "FAIL", "NIL", "the Done-when map names no criterion for it"))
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
