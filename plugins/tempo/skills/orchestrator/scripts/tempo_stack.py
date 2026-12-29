#!/usr/bin/env python3
"""GitHub stacks of pull requests: say whether a repo can use them, show one, link pull requests into one, merge one.

Standalone: it keeps no state, and needs Python 3.9 and a logged-in gh.

Usage:
  tempo_stack.py check [--base BRANCH] [--repo DIR]
  tempo_stack.py status --pr N [--json] [--repo DIR]
  tempo_stack.py link --prs A,B,C [--poll S] [--repo DIR]            bottom to top, 2 to 100 pull requests
  tempo_stack.py merge --pr N --head SHA [--method squash|merge|rebase] [--dry-run] [--max S] [--poll S] [--repo DIR]
  tempo_stack.py merge --pr N --uuid U [--max S] [--poll S] [--repo DIR]   go on polling a merge already asked for
N is a number, #number or a pull request URL; a URL picks the repository and host, else the --repo folder's (default: this
folder) on gh's default host. --head is the full 40-character SHA of N's head. --method defaults to squash, --max to 600
seconds, --poll to 2 seconds for link and 5 for merge.

check asks GitHub whether the repository offers stacks, and reads .github at the remote's --base branch (default: the
remote's default branch) for automation that cannot handle a stack: GitHub refuses the old merge call for a stacked pull
request, and one above another has that one's branch as its base. status prints the stack N is in. link creates the
stack, adds the missing top pull requests, or unstacks and creates it again when every pull request of each old stack is
listed. merge merges N and the open pull requests below it. merge runs only when a person says merge, and this script does
not judge readiness: GitHub merges pull requests whose checks still run when no rule forbids it.

Result lines on stdout (<n> is a stack number):
  STACKS: OK | OFF <why> | UNKNOWN <why>    check
  WARN: <file>:<line> <why>                 check: the repository's own automation at that line
  STACK: <n>  BASE: <ref>  OPEN: yes|no
  PR: #N  STATE: open|closed|merged  DRAFT: yes|no  HEAD: <ref>@<sha>   bottom to top
  STACK: NONE                               the pull request is in no stack (--json: {"stack": null})
  STACK: OFF <why>                          the repository does not offer stacks
  LINKED: stack <n>  PRS: #A #B
  ADDED: #C to stack <n>
  UNCHANGED: stack <n> already holds #A #B
  UNSTACKED: stack <n>
  UNLINKED: #A #B ... are now|may now be in no stack (<cause>); run link again
  WILL MERGE: #N  HEAD: <ref>@<sha>
  ASKED: uuid <u>
  DRY-RUN: nothing asked
  MERGED: <sha>
  FAILED: <message>
  PENDING: uuid <u>  go on with: merge --pr N --uuid <u>
  ENQUEUED: <message>                       added to a merge queue, not merged yet
  UNKNOWN: <text>                           no answer to the merge request: GitHub may be merging
  REFUSED: <reason>
  ERROR: <cause>

Exit codes: 0 done (also STACK: NONE, STACKS: UNKNOWN and a dry run); 1 ERROR; 2 usage; 3 REFUSED; 4 FAILED; 5 PENDING; 6 UNKNOWN;
7 ENQUEUED; 9 STACK: OFF or STACKS: OFF. After UNLINKED: the code is 9 when stacks are off, else 1.
"""
import argparse
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tempo_ci  # noqa: E402

VERSION_HEADER = "X-GitHub-Api-Version: 2026-03-10"
TIMEOUT = 60  # seconds for one gh call
TRIES = 4  # failed writes before link gives up
NO_REMOTE = "unable to expand placeholder"  # gh, in a folder with no usable GitHub remote: it asked nothing
PERSON = "merge runs only when a person says merge."
READINESS = ("This script does not judge readiness: GitHub merges pull requests whose checks still run when no rule "
             "forbids it.")
# what a call, or an answer with a shape nobody expected, can raise
BROKEN = (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired)


class Stop(Exception):
    """A run that ends here: the exit code, the line's prefix and its cause."""

    def __init__(self, code, prefix, cause):
        super().__init__(cause)
        self.code, self.line, self.cause = code, prefix + cause, cause


def error(cause):
    return Stop(1, "ERROR: ", cause)


def refused(reason):
    return Stop(3, "REFUSED: ", reason)


class Pr(NamedTuple):
    raw: str
    number: int
    where: Optional[tuple]  # (host, owner/repo) of a URL, lower case
    url: Optional[str]


class Ctx:
    def __init__(self, cwd, url=None):
        self.cwd = cwd
        self.repo, self.host = tempo_ci.repo_api(url)

    def name(self):
        return "of --repo's folder" if "{" in self.repo else self.repo[len("repos/"):]


def answered(err):
    """(HTTP status, cause) from gh's error text, which runs from its first `gh:` line to the end: a message may span
    lines. The status is the last `(HTTP n)`, else the n of `gh: HTTP n`; None when GitHub answered nothing."""
    lines = err.splitlines()
    text = lines[next((i for i, x in enumerate(lines) if x.startswith("gh:")), len(lines)):]
    found = [(int(m[1]), i) for i, x in enumerate(text) for m in re.finditer(r"\(HTTP (\d{3})\)", x)]
    if found:
        status, last = found[-1]
        return status, " ".join(x.strip() for x in text[:last + 1] if x.strip())
    bare = re.match(r"gh: HTTP (\d{3})", text[0]) if text else None
    return (int(bare[1]) if bare else None), tempo_ci.gh_cause(err)


def api(ctx, path, *flags):
    """The one gh call: (status, body). Status 200 when gh succeeds, else GitHub's HTTP status, with the body's `cause`
    set to gh's words; None for a lost reply (no HTTP answer, or a 5xx). A local failure (no login, no repository,
    no usable GitHub remote) raises."""
    try:
        code, out, err = tempo_ci.gh_run(ctx.cwd, "api", "-H", VERSION_HEADER, *ctx.host, path, *flags, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, {"cause": f"gh gave no reply within {TIMEOUT} s"}
    try:
        body = json.loads(out) if out.strip() else None
    except ValueError:
        if code == 0:
            return None, {"cause": "the reply could not be read"}
        body = None
    if code == 0:
        return 200, body
    status, cause = answered(err)
    if code == 4 or (status is None and any(p in err for p in (*tempo_ci.PERMANENT, NO_REMOTE))):
        raise tempo_ci.gh_error(("api", path), code, out, err)
    body = body if isinstance(body, dict) else {}
    body["cause"] = cause or f"exit {code}"
    return (None if status is None or status >= 500 else status), body


def why(status, body):
    """What went wrong, from api()'s answer."""
    if status == 200:
        return "GitHub gave an answer this script cannot read"
    if status is None:
        return f"no answer from GitHub ({body['cause']})"
    errors = body.get("errors") or []
    return body["cause"] + "".join(f": {e['message']}" for e in errors if isinstance(e, dict) and e.get("message"))


def not_there(ctx):
    return error(f"repository {ctx.name()} not there, or no read access")


def read(ctx, path, kind=dict):
    status, body = api(ctx, path)
    if status != 200 or not isinstance(body, kind):
        raise error(why(status, body))
    return body


def pull(ctx, n):
    """`pulls/N`; from then on ctx names the pull request's own repository and host."""
    status, body = api(ctx, f"{ctx.repo}/pulls/{n}")
    if status == 404:
        repo_status, repo_body = api(ctx, ctx.repo)
        if repo_status == 404:
            raise not_there(ctx)
        if repo_status != 200:
            raise error(why(repo_status, repo_body))
        raise error(f"no pull request #{n} in the repository {ctx.name()}")
    if status != 200 or not isinstance(body, dict):
        raise error(why(status, body))
    if body.get("html_url"):
        ctx.repo, ctx.host = tempo_ci.repo_api(body["html_url"])
    return body


def stacks_off(ctx):
    """What a 404 on the repository's stacks means: they are off, unless the repository itself cannot be read."""
    status, body = api(ctx, ctx.repo)
    if status == 404:
        return not_there(ctx)
    if status != 200:
        return error(why(status, body))
    return Stop(9, "STACK: OFF ", f"the repository {ctx.name()} does not offer stacked pull requests "
                                  "(GitHub answers 404 on its stacks)")


def stack_of(ctx, n):
    """The stack that holds PR n (the open one of several), or None."""
    status, body = api(ctx, f"{ctx.repo}/stacks?pull_request={n}")
    if status == 404:
        raise stacks_off(ctx)
    if status != 200 or not isinstance(body, list):
        raise error(why(status, body))
    return next((s for s in body if s.get("open")), body[0] if body else None)


def hashes(numbers):
    return " ".join(f"#{n}" for n in numbers)


def say(line):
    print(line, flush=True)


# check

# (what a line of .github holds, why it does not work with a stack)
UNSUITED = (
    (r"pulls/[^/[:space:]]+/merge([^-[:alnum:]_]|$)", "calls the old merge API, which GitHub refuses for a pull request in a stack"),
    (r"mergePullRequest|pulls\.merge\(", "calls a merge that is not known to work on a pull request in a stack"),
    (r"gh pr merge", "runs `gh pr merge`, which is not known to work on a pull request in a stack"),
    (r"base\.ref[^=!]*[=!]=|baseRefName|gh pr list.*--base", "picks pull requests by their base branch, and one above another "
                                                          "in a stack has that one's branch as its base"),
)


def offered(cwd):
    """(OK, OFF or UNKNOWN; why): whether GitHub offers stacks in the repository of the folder. Asks once."""
    try:
        ctx = Ctx(cwd)
        status, body = api(ctx, f"{ctx.repo}/stacks?per_page=1")
        if status == 200:
            return "OK", ""
        raise stacks_off(ctx) if status == 404 else error(why(status, body))
    except Stop as e:
        return ("OFF" if e.code == 9 else "UNKNOWN"), e.cause
    except BROKEN as e:
        return "UNKNOWN", str(e)


def unsuited(cwd, base=None):
    """["<file>:<line> <why>"] of the repository's own automation that cannot handle a stack, as the remote's base branch
    has it. A bot that lives elsewhere (a GitHub App) is not seen."""
    def git(*args):
        try:
            r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=TIMEOUT, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return r.stdout if r.returncode == 0 else ""

    ref = next((x for x in ([f"refs/remotes/origin/{base}"] if base else []) + ["refs/remotes/origin/HEAD", "HEAD"]
                if git("rev-parse", "--verify", "--quiet", f"{x}^{{commit}}")), None)
    found = {}
    for pattern, reason in UNSUITED if ref else ():
        for row in git("grep", "-n", "-I", "-z", "-E", "-e", pattern, ref, "--", ".github").splitlines():
            where, _, rest = row.partition("\0")
            line, text = re.split(r"[:\0]", rest + ":", maxsplit=1)
            path = where[len(ref) + 1:]
            if text.lstrip().startswith("#") or path.endswith(".md") or (pattern == "gh pr merge" and "--auto" in text):
                continue
            found.setdefault((path, int(line)), reason)
    return [f"{path}:{line} {reason}" for (path, line), reason in sorted(found.items())]


def check_command(a):
    word, cause = offered(a.repo)
    say(f"STACKS: {word} {cause}".rstrip())
    for x in unsuited(a.repo, a.base) if word != "OFF" else ():
        say(f"WARN: {x}")
    return 9 if word == "OFF" else 0


# status

def status_command(a):
    ctx = Ctx(a.repo, a.pr.url)
    pull(ctx, a.pr.number)
    stack = stack_of(ctx, a.pr.number)
    if stack is None:
        say(json.dumps({"stack": None}) if a.json else "STACK: NONE")
        return 0
    prs = stack["pull_requests"]
    if a.json:
        say(json.dumps({"stack": stack["number"], "base": stack["base"]["ref"], "open": stack["open"],
                        "pull_requests": [{**{k: p.get(k) for k in ("number", "state", "draft", "merged_at")},
                                           "head": {"ref": p["head"]["ref"], "sha": p["head"]["sha"]}}
                                          for p in prs]}))
        return 0
    say(f"STACK: {stack['number']}  BASE: {stack['base']['ref']}  OPEN: {'yes' if stack['open'] else 'no'}")
    for p in prs:
        say(f"PR: #{p['number']}  STATE: {'merged' if p.get('merged_at') else p['state']}  "
            f"DRAFT: {'yes' if p.get('draft') else 'no'}  HEAD: {p['head']['ref']}@{p['head']['sha']}")
    return 0


# link

def check_chain(ctx, prs):
    """Every listed PR is open, lives in the base repository and sits on the branch of the one below."""
    heads = [(p.number, pull(ctx, p.number)) for p in prs]
    home = heads[0][1]["base"]["repo"]["full_name"].lower()
    for i, (n, body) in enumerate(heads):
        if body["state"] != "open":
            raise refused(f"#{n} is not open")
        if ((body["head"].get("repo") or {}).get("full_name") or "").lower() != home:
            raise refused(f"#{n} has its head outside the repository {home}")
        if i:
            below, ref = heads[i - 1][0], heads[i - 1][1]["head"]["ref"]
            if body["base"]["ref"] != ref:
                raise refused(f"#{n} has the base branch {body['base']['ref']}, not {ref}, the head branch of #{below}")


class Link:
    def __init__(self, ctx, listed, pause):
        self.ctx, self.listed, self.pause = ctx, listed, pause
        self.tries, self.sent = 0, False
        self.lost = {}  # (kind, stack number or None) -> PRs: a write with a lost reply, until a read shows it done
        self.reported = False  # LINKED already said for a lost create
        self.unstacks = {}  # stack number: {"members": set, "state": confirmed|unknown|refused}
        self.create_unsure = False
        self.held = set()  # the listed PRs the last complete stacks read found in a stack

    def run(self):
        while True:
            found = self.read_stacks()
            self.settle_lost(found)
            step = self.decide(found)
            if step is None:
                return 0
            if self.tries >= TRIES:
                raise error(f"gave up after {TRIES} tries: {self.last}")
            if self.write(*step):
                return 0

    def read_stacks(self):
        """The stacks that hold the listed PRs, by number."""
        found = {}
        for n in self.listed:
            stack = stack_of(self.ctx, n)
            if stack is not None:
                found[stack["number"]] = stack
        self.held = {p["number"] for stack in found.values() for p in stack["pull_requests"]} & set(self.listed)
        return found

    def settle_lost(self, found):
        """Say what a write with a lost reply turns out to have done, before anything else comes of the same read. It
        may apply later than the next read, so it stays listed until one shows it."""
        for (kind, number), prs in list(self.lost.items()):
            numbers = [p["number"] for p in found[number]["pull_requests"]] if number in found else []
            if kind == "create":
                made = next((n for n, stack in found.items()
                             if [p["number"] for p in stack["pull_requests"]][:len(prs)] == prs), None)
                if made is None:
                    continue
                self.linked(made)
                self.reported = True
            elif kind == "add":
                if not numbers or not set(prs) <= set(numbers):
                    continue
                self.added(number, prs)
            else:
                if set(prs) <= set(numbers):
                    continue
                kept = [p["number"] for p in (found[number]["pull_requests"] if numbers else [])
                        if p["number"] in self.listed and not p.get("merged_at") and p["state"] == "open"]
                if kept:
                    raise error(f"unstacking stack {number} left {hashes(kept)} in it")
                say(f"UNSTACKED: stack {number}")
            del self.lost[kind, number]

    def decide(self, found):
        """The one write to send now, as (kind, stack number, PRs); None when the stack is as listed."""
        for stack in found.values():
            for p in stack["pull_requests"]:
                if p["number"] in self.listed and (p.get("merged_at") or p["state"] != "open"):
                    raise refused(f"#{p['number']} is {'merged' if p.get('merged_at') else 'not open'}")
        if not found:
            return "create", None, self.listed
        if len(found) == 1:
            (number, stack), = found.items()
            unmerged = [p["number"] for p in stack["pull_requests"] if not p.get("merged_at")]
            if unmerged == self.listed:
                if self.sent:
                    if not self.reported:
                        self.linked(number)
                else:
                    say(f"UNCHANGED: stack {number} already holds {hashes(self.listed)}")
                return None
            if unmerged and self.listed[:len(unmerged)] == unmerged:
                return "add", number, self.listed[len(unmerged):]
        dropped = [f"#{p['number']} (stack {number})" for number, stack in found.items()
                   for p in stack["pull_requests"] if p["number"] not in self.listed]
        if dropped:
            raise refused(f"{', '.join(dropped)} would drop out; list every pull request of each stack that is rebuilt")
        number, stack = next(iter(found.items()))
        return "unstack", number, [p["number"] for p in stack["pull_requests"]]

    def write(self, kind, number, prs):
        """Send one write. True when the run is done."""
        path = f"{self.ctx.repo}/stacks" + ("" if kind == "create" else f"/{number}/{kind}")
        flags = ["-X", "POST"]
        if kind != "unstack":
            for n in prs:
                flags += ["-F", f"pull_requests[]={n}"]
        self.sent = True
        status, body = api(self.ctx, path, *flags)
        if kind == "create" and status == 200 and not (isinstance(body, dict) and body.get("number")):
            status, body = None, {"cause": "the reply named no stack"}
        if status == 200:
            self.lost.pop((kind, number), None)
            if kind == "create":
                self.linked(body["number"])
                return True
            if kind == "add":
                self.added(number, prs)
                self.linked(number)
                return True
            self.unstacked(number, prs, body)
            return False
        cause = why(status, body)
        if kind == "unstack":
            self.record(number, prs, "unknown" if status is None else "refused")
            if status is None:
                self.held.difference_update(prs)
        if kind == "create" and (status is None or "already part of a stack" in str(body.get("message"))):
            self.create_unsure = True
        if status == 404:
            found = self.read_stacks()  # raises when stacks are off
            self.settle_lost(found)
            if kind == "create" or number in found:
                raise error(f"{cause}: this login may have no write access to {self.ctx.name()}")
        elif status is None:
            self.lost[kind, number] = prs
        elif status != 409:
            raise error(cause)
        self.tries, self.last = self.tries + 1, cause
        if status != 404:
            time.sleep(self.pause)
        return False

    def record(self, number, members, state):
        entry = self.unstacks.setdefault(number, {"members": set(), "state": state})
        entry["members"].update(members)
        if state != "refused":  # a refused retry says nothing about an earlier try whose reply was lost
            entry["state"] = state

    def unstacked(self, number, members, body):
        """An answered unstack: 204 has no body, 200 holds what stayed in the stack."""
        left = body.get("pull_requests") if isinstance(body, dict) else None
        stayed = [p["number"] for p in left or []]
        self.record(number, members, "confirmed")
        self.held.difference_update(set(members) - set(stayed))
        kept = [n for n in self.listed if n in stayed]
        if kept:
            self.unstacks[number]["members"].difference_update(stayed)
            raise error(f"unstacking stack {number} left {hashes(kept)} in it")
        say(f"UNSTACKED: stack {number}")

    def added(self, number, prs):
        for n in prs:
            say(f"ADDED: #{n} to stack {number}")

    def linked(self, number):
        say(f"LINKED: stack {number}  PRS: {hashes(self.listed)}")

    def unlinked(self, cause):
        """The UNLINKED line for the PRs this run took out of a stack, or None."""
        entries = [e for e in self.unstacks.values() if e["state"] != "refused" and e["members"]]
        named = set().union(*(e["members"] for e in entries)) - self.held
        if not named:
            return None
        sure = not self.create_unsure and all(e["state"] == "confirmed" for e in entries if e["members"] & named)
        return (f"UNLINKED: {hashes(n for n in self.listed if n in named)} "
                f"{'are now' if sure else 'may now be'} in no stack ({cause}); run link again")


def link_command(a):
    repos = {p.where for p in a.prs if p.where}
    if len(repos) > 1:
        urls = [p.url for p in a.prs if p.url]
        other = next(p for p in a.prs if p.where and p.where != next(q.where for q in a.prs if q.where))
        raise refused(f"{urls[0]} and {other.url} name different repositories")
    ctx = Ctx(a.repo, next((p.url for p in a.prs if p.url), None))
    check_chain(ctx, a.prs)
    link = Link(ctx, [p.number for p in a.prs], a.poll)
    try:
        return link.run()
    except (Stop, *BROKEN) as e:
        stop = e if isinstance(e, Stop) else error(str(e))
        line = link.unlinked(stop.cause)
        if not line:
            raise stop
        say(stop.line)
        say(line)
        return 9 if stop.code == 9 else 1


# merge

def go_on(a, uuid):
    repo = "" if a.repo == "." else f" --repo {shlex.quote(a.repo)}"
    return f"merge --pr {shlex.quote(a.pr.raw)} --uuid {shlex.quote(uuid)}{repo}"


def outcome(body):
    """The exit code of a finished merge request, its line printed; None while it is pending or cannot be read."""
    status, details = body.get("status"), body.get("details") or {}
    if status == "merged":
        say(f"MERGED: {details.get('sha')}")
        return 0
    if status == "failed":
        say(f"FAILED: {details.get('message')}")
        return 4
    if status == "enqueued":
        say(f"ENQUEUED: {details.get('message')}")
        return 7
    return None


def poll(ctx, a, uuid):
    n, end = a.pr.number, time.time() + a.max
    path = f"{ctx.repo}/pulls/{n}/merge-async/{quote(uuid, safe='')}"
    while True:
        try:
            status, body = api(ctx, path)
        except BROKEN as e:
            raise error(f"{e}  go on with: {go_on(a, uuid)}")
        last = time.time() + a.poll > end
        if status == 200:
            code = outcome(body) if isinstance(body, dict) else None
            if code is not None:
                return code
        elif status == 404:
            raise error(f"no merge request {uuid} for #{n} (unknown, or older than 24 hours)")
        elif status not in (None, 429):
            raise error(f"{why(status, body)}  go on with: {go_on(a, uuid)}")
        if last:
            say(f"PENDING: uuid {uuid}  go on with: {go_on(a, uuid)}")
            return 5
        time.sleep(a.poll)


def checked_chain(ctx, a):
    """Every check before the merge is asked for: the unmerged PRs up to N, bottom to top, as (number, ref, sha)."""
    n = a.pr.number
    body = pull(ctx, n)
    stack = stack_of(ctx, n)
    if stack is None:
        raise refused(f"#{n} is in no stack; use gh pr merge")
    prs = stack["pull_requests"]
    upto = [p["number"] for p in prs].index(n) + 1
    # N may merge or move between the two reads: judge both
    reads = (body, prs[upto - 1])
    if any(r.get("merged_at") for r in reads):
        raise refused(f"#{n} is already merged")
    for head in (r["head"]["sha"] for r in reads):
        if head.lower() != a.head:
            raise refused(f"#{n} has moved: its head is {head}, not {a.head}")
    chain, drafts = [], [p["number"] for p in prs[:upto] if not p.get("merged_at") and p.get("draft")]
    for p in (p for p in prs[:upto] if not p.get("merged_at")):
        if p["state"] != "open":
            raise refused(f"#{p['number']} is closed")
        chain.append((p["number"], p["head"]["ref"], p["head"]["sha"]))
    if drafts:  # all of them at once: GitHub merges none while one below is a draft
        raise refused(f"#{drafts[0]} is a draft" if not drafts[1:] else f"{hashes(drafts)} are drafts")
    for (low, _, low_sha), (up, up_ref, up_sha) in zip(chain, chain[1:]):
        if read(ctx, f"{ctx.repo}/compare/{low_sha}...{up_sha}").get("status") not in ("ahead", "identical"):
            raise refused(f"#{low} and #{up} are not one line (#{up} does not contain the head of #{low}); "
                          f"the stack needs a rebase: update {up_ref} first")
    return chain


def merge_command(a):
    ctx, n = Ctx(a.repo, a.pr.url), a.pr.number
    if a.uuid:
        return poll(ctx, a, a.uuid)
    for number, ref, sha in checked_chain(ctx, a):
        say(f"WILL MERGE: #{number}  HEAD: {ref}@{sha}")
    if a.dry_run:
        say("DRY-RUN: nothing asked")
        return 0
    # sent once: nothing below comes back to it
    status, body = api(ctx, f"{ctx.repo}/pulls/{n}/merge-async", "-X", "PUT", "-f", f"sha={a.head}",
                       "-f", f"merge_method={a.method}")
    details = body.get("details") or {} if isinstance(body, dict) else {}
    if status == 200 and isinstance(body, dict):
        code = outcome(body)
        if code is not None:
            return code
        if body.get("status") == "pending" and details.get("uuid"):
            say(f"ASKED: uuid {details['uuid']}")
            return poll(ctx, a, details["uuid"])
    if status in (None, 200):
        say(f"UNKNOWN: no usable answer to the merge request; GitHub may be merging, so do not ask again; "
            f"check status --pr {shlex.quote(a.pr.raw)}")
        return 6
    if status == 409 and details.get("uuid"):
        head = details.get("expected_head_sha") or ""
        note = f"  (that request is for head {head}, not --head)" if head and head.lower() != a.head else ""
        say(f"PENDING: uuid {details['uuid']}{note}  go on with: {go_on(a, details['uuid'])}")
        return 5
    if status == 400 and body.get("status") == "failed":
        return outcome(body)
    raise error(why(status, body))


# command line

def pr_arg(value):
    value = value.strip()
    if not tempo_ci.PR_ARG.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a number, #number or a pull request URL")
    url = re.match(r"https?://([^/]+)/([^/]+/[^/]+)/pull/([0-9]+)", value)
    if url:
        return Pr(value, int(url[3]), (url[1].lower(), url[2].lower()), value)
    return Pr(value, int(value.lstrip("#")), None, None)


def prs_arg(value):
    prs = [pr_arg(x) for x in re.split(r"[,\s]+", value) if x]
    if not 2 <= len(prs) <= 100:
        raise argparse.ArgumentTypeError("give 2 to 100 pull requests, bottom to top")
    one_repo = len({p.where for p in prs if p.where}) <= 1
    if len({(None if one_repo else p.where, p.number) for p in prs}) != len(prs):
        raise argparse.ArgumentTypeError("a pull request is listed twice")
    return prs


def sha_arg(value):
    if not re.fullmatch(r"[0-9a-fA-F]{40}", value):
        raise argparse.ArgumentTypeError("give the full 40-character SHA of the head")
    return value.lower()


def seconds(value):
    return max(float(value), 0.0)


def parser():
    p = argparse.ArgumentParser(prog="tempo_stack.py",
                                description=f"GitHub stacks of pull requests. {PERSON} {READINESS}")
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("check", help="whether the repository can use stacks")
    s.add_argument("--base", help="the branch whose .github is read")
    s.add_argument("--repo", default=".")
    s = sp.add_parser("status", help="show the stack a pull request is in")
    s.add_argument("--pr", type=pr_arg, required=True)
    s.add_argument("--json", action="store_true")
    s.add_argument("--repo", default=".")
    s = sp.add_parser("link", help="link pull requests into a stack")
    s.add_argument("--prs", type=prs_arg, required=True, help="bottom to top, split by commas")
    s.add_argument("--poll", type=seconds, default=2)
    s.add_argument("--repo", default=".")
    s = sp.add_parser("merge", help="merge a pull request and the open ones below it",
                      description=f"Merge a pull request and the open ones below it. {PERSON} {READINESS}")
    s.add_argument("--pr", type=pr_arg, required=True)
    s.add_argument("--head", type=sha_arg)
    s.add_argument("--uuid", help="go on polling a merge already asked for")
    s.add_argument("--method", choices=("squash", "merge", "rebase"), default="squash")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--max", type=seconds, default=600)
    s.add_argument("--poll", type=seconds, default=5)
    s.add_argument("--repo", default=".")
    return p


def main(argv=None):
    p = parser()
    a = p.parse_args(argv)
    if a.cmd == "merge":
        if a.uuid is not None and (a.head or a.dry_run or not a.uuid):
            p.error("--uuid takes a value, and goes without --head and --dry-run")
        if a.uuid is None and not a.head:
            p.error("merge needs --head, or --uuid")
    try:
        if not a.repo or not Path(a.repo).is_dir():
            raise error(f"--repo {a.repo} is not a folder; give the checkout's path")
        return {"check": check_command, "status": status_command, "link": link_command, "merge": merge_command}[a.cmd](a)
    except Stop as e:
        say(e.line)
        return e.code
    except BROKEN as e:
        say(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
