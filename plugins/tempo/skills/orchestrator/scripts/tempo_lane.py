#!/usr/bin/env python3
"""TEMPO lane: is this change still small enough for the fast lane? It reads the real diff, not the plan (orchestrator 3.1.1).

  tempo_lane.py <task dir> --repo R --base SHA --head REF

The change is lane M when one of these holds:
  size          more than 3 production files, or more than 150 production lines (added + removed); tests, docs, images,
                translations, lockfiles and generated files do not count
  sensitive     tempo_sensitive.py finds code that can do harm, or cannot read the diff
  dependency    a dependency manifest, lockfile or toolchain pin changed
  CI            a CI file changed
  new screen    a page or screen file was added, or a line that registers a screen's route
  concurrency   a changed line holds a lock, a thread, a coroutine, an isolate, a worker or a transaction
  review        a review round of the task, a CI or QA round too, confirms a HIGH finding, or a blocking one is left after the
                first fix
New screen and concurrency are read from names and words: they prefer a false alarm to a miss.
Prints one of
  LANE: S | <n> production files, <n> lines        exit 0
  LANE: S | kept (set by Jorge): <reasons>         exit 0: the state shows `Lane kept`; the security review is still owed
  LANE: M | <reasons>                              exit 3: `set --lane M --fast off`, then orchestrator 3.1.1 step 7
Exit 2 on a usage or git error. `tempo_state.py` refuses QA and SHIP, and tempo_audit.py fails, while a task of the fast
lane breaks a limit. Import it: broken(d, st, repo, head) -> [reasons]. Standard library only, plus git.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_affected  # noqa: E402
import tempo_sensitive  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

FILES, LINES = 3, 150
NOT_COUNTED = re.compile(
    tempo_sensitive.TESTS + r"|(?i:\.(arb|po|pot|strings|xliff|snap|map|lock|lockb)$|\.min\.(js|css)$"
    r"|(^|/)(locales?|i18n|l10n|lang|translations)/.*\.(json|ya?ml|properties)$"
    r"|\.(g|freezed|gr|mocks|pb|pbenum|pbjson|pbgrpc)\.dart$|\.pb\.go$|_pb2(_grpc)?\.pyi?$|\.generated\.[^/]+$"
    r"|(^|/)(__generated__|generated|node_modules|vendor)/)")
DEPENDENCY = re.compile(r"(^|/)(requirements[^/]*\.(txt|in)|Pipfile(\.lock)?|setup\.(py|cfg)|composer\.(json|lock)|Gemfile|Podfile(\.lock)?|npm-shrinkwrap\.json|"
                        r"Package\.(swift|resolved)|packages\.config|Directory\.(Packages|Build)\.props|[^/]+\.versions\.toml|environment\.ya?ml|constraints[^/]*\.txt|mix\.exs|"
                        r"build\.sbt|deps\.edn|go\.work|Cartfile|vcpkg\.json|conanfile\.(txt|py)|[^/]+\.(csproj|fsproj|vbproj|gemspec|lock|lockfile))$"
                        r"|(^|/)requirements/([^/]+/)*[^/]+\.(txt|in)$")
# CI for this check only: tempo_state.CI_FILE also decides which CI fixes skip the review.
CI = re.compile(tempo_state.CI_FILE.pattern + r"|(^|/)\.github/actions/|^\.gitlab/|(^|/)action\.ya?ml$|^\.(drone|woodpecker|appveyor)\.ya?ml$|^\.woodpecker/|^appveyor\.yml$")
SCREEN_FILE = re.compile(r"(^|/)(pages|screens|views|activities)/([^/]+/)*[^/]+\.(tsx|jsx|vue|svelte|dart|kt|swift|html|erb)$"
                         r"|(^|/)app/([^/]+/)*page\.(tsx|jsx|ts|js)$|(^|/)\+page\.svelte$"
                         r"|(_(screen|page|view)\.dart|(Screen|Page|Activity|Fragment|ViewController|View)\.(tsx|jsx|vue|kt|java|swift|dart))$")
SCREEN_LINE = re.compile(r"<Route\b|\bGoRoute\(|\bMaterialPageRoute\b|\bCupertinoPageRoute\b|\bcomposable\(\s*[\"']|\bpath:\s*[\"'].*\b(?:component|element|loadComponent)\s*:"
                         r"|<activity\b|\bStack\.Screen\b")
CONCURRENCY = re.compile(
    r"\b(?:threading|multiprocessing|concurrent\.futures|(?:Thread|Process)Pool\w*|Mutex|RwLock|RWMutex|Semaphore|ReentrantLock|synchronized|WaitGroup|"
    r"create_task|run_in_executor|CompletableFuture|ExecutorService|DispatchQueue|worker_threads|select_for_update|flock|lockf|CountDownLatch|AtomicInteger|AtomicLong)\b"
    r"|\bThread\s*\(|\b[Ll]ock(?:ed)?\s*\(|\.(?:lock|acquire)\s*\(|\bgo\s+func\b|\bmake\(chan\b|\bIsolate\.\w+|\bnew\s+(?:Shared)?Worker\s*\(|\basyncio\.(?:gather|Lock|Queue|TaskGroup)\b"
    r"|\b(?:trans(?:action|act)|runTransaction|beginTransaction|atomic)\s*\(|\$transaction\b|@Transactional\b|\b(?:BEGIN|COMMIT|ROLLBACK)\b|\bFOR UPDATE\b"
    r"|\bwith\s+[\w.]*[Ll]ock\w*|\bwith(?:Transaction|Lock|Context)\b|\btransaction\s*(?:do\b|\{)|\.begin(?:_nested|Transaction)?\s*\(|\bExecutors\.|\bDispatchers\."
    r"|\b(?:launch|async|runBlocking|coroutineScope)\s*(?:\([^()]*\)\s*)?\{|\.(?:launch|async)\s*\(|\bThread\.\w|\bTask\.(?:Run|WhenAll)\b|\b(?:thread|tokio|task)::spawn\b|\bstd::thread\b")
IN_FILE = {".go": re.compile(r"\bgo\s+[\w.]+\("), ".dart": re.compile(r"\bcompute\s*(?:<[^>]*>)?\("), ".swift": re.compile(r"\bTask\s*(?:\.detached\s*)?\{")}  # words other languages use for other things


def git(repo, *args):
    try:
        r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True)
    except (OSError, ValueError) as e:
        raise tempo_sensitive.Fail(str(e))
    if r.returncode:
        raise tempo_sensitive.Fail((r.stderr.decode("utf-8", "replace").strip() or "git failed").splitlines()[0])
    return r.stdout.decode("utf-8", "replace")


def files_of(repo, base, head):
    """[(path, changed lines)] of the change; a rename is its new path and what changed in it."""
    if str(base).startswith("-") or str(head).startswith("-"):
        raise tempo_sensitive.Fail("a commit does not start with '-'")
    out, rows, i = git(repo, "diff", "--no-ext-diff", "--no-relative", "--numstat", "-M", "-z", base, head).split("\0"), [], 0
    while i < len(out) and out[i]:
        added, gone, path = out[i].split("\t", 2)
        i += 1
        if not path:  # its old and new name follow
            path, i = out[i + 1], i + 2
        rows.append((path, sum(int(n) for n in (added, gone) if n != "-")))
    return rows


def some(items):
    items = list(dict.fromkeys(items))
    return ", ".join(items[:3]) + (f" and {len(items) - 3} more" if len(items) > 3 else "")


def measure(repo, base, head):
    """(the limits this diff breaks, production files, production lines). Raises tempo_sensitive.Fail on a git error."""
    rows = files_of(repo, base, head)
    paths = [p for p, _ in rows]
    ci = [p for p in paths if CI.search(p)]
    deps = [p for p in paths if p.rsplit("/", 1)[-1] in tempo_affected.MANIFESTS or DEPENDENCY.search(p)]
    code = [(p, n) for p, n in rows if p not in ci and not NOT_COUNTED.search(p) and not tempo_affected.no_code({}, [p])]
    lines = sum(n for _, n in code)
    out = []
    if len(code) > FILES:
        out.append(f"{len(code)} production files (over {FILES})")
    if lines > LINES:
        out.append(f"{lines} production lines (over {LINES})")
    if hits := tempo_sensitive.find(repo, base, head):
        out.append(f"sensitive: {', '.join(tempo_sensitive.codes(hits))} ({some(h[1] for h in hits)})")
    if deps:
        out.append(f"dependency: {some(deps)}")
    if ci:
        out.append(f"CI: {some(ci)}")
    changed = [(p, sign, text) for p, _, sign, text in tempo_sensitive.lines(repo, base, head) if not tempo_sensitive.COMMENT.match(text)]
    counted = {p for p, _ in code}
    added = git(repo, "diff", "--no-ext-diff", "--no-relative", "--name-only", "-M", "--diff-filter=A", "-z", base, head).split("\0")
    if new := [p for p in added if p in counted and SCREEN_FILE.search(p)] + [p for p, sign, text in changed if sign == "+" and SCREEN_LINE.search(text)]:
        out.append(f"new screen: {some(new)}")
    if busy := [p for p, _, text in changed if CONCURRENCY.search(text) or (rx := IN_FILE.get(Path(p).suffix)) and rx.search(text)]:
        out.append(f"concurrency: {some(busy)}")
    return out, len(code), lines


def reviewed(d):
    """What the task's review rounds say against the fast lane."""
    out = []
    rounds = sorted((not m[1], int(m[1] or m[2] or m[3]), p) for p in Path(d).glob("findings-*.md") if (m := tempo_state.ROUND_FILE.match(p.name)))
    for i, (other, _, p) in enumerate(rounds):
        text = p.read_text(encoding="utf-8", errors="replace")
        if re.search(r"^###\s+F-\d+:\s*HIGH\b", tempo_state.section(text, 2), re.M):
            out.append(f"a HIGH finding ({p.name})")
        elif i and not other and re.match(r"[-*\s]*FAIL\b", tempo_state.section(text, 6)):
            out.append(f"a blocking finding after the fix ({p.name})")
    return out


def broken(d, st, repo, head):
    """The limits a task of the fast lane breaks at `head`; [] for any other task, and for a lane Jorge set himself."""
    if not st.get("fast") or st.get("lane") not in (None, "TBD", "S") or st.get("keep_lane"):
        return []
    try:
        return measure(repo, st.get("base_commit"), head)[0] + reviewed(d)
    except tempo_sensitive.Fail as e:
        return [f"the diff cannot be read: {e}"]


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--repo", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--head", required=True)
    a = p.parse_args(argv)
    d = Path(a.dir).resolve()
    st = tempo_state.read(d)
    if st is None:
        print(f"tempo_lane: {d} is not a task", file=sys.stderr)
        return 2
    try:
        why, files, lines = measure(a.repo, a.base, a.head)
    except tempo_sensitive.Fail as e:
        print(f"tempo_lane: {e}", file=sys.stderr)
        return 2
    why += reviewed(d)
    if why and not st.get("keep_lane"):
        print(f"LANE: M | {'; '.join(why)}")
        return 3
    print(f"LANE: S | kept (set by Jorge): {'; '.join(why)}" if why else f"LANE: S | {files} production files, {lines} lines")
    return 0


if __name__ == "__main__":
    sys.exit(main())
