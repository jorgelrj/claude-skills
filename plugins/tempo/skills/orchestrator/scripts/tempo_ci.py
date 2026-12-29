#!/usr/bin/env python3
"""TEMPO CI wait: watch an open PR until it is green and quiet, and collect what a red check says.

Used by the CI-WAIT stage (orchestrator 3.12.1), which runs after SHIP when `limits.ci_rounds` is above 0.
It never waits for the merge or a person's approval, and TEMPO never merges. It reads the PR with `gh` only.

Usage: tempo_ci.py <command> --pr N [--repo DIR]   (approvals and required take --base, ack --file and --until, instead)
watch, collect and reviewers take --pr N, #N or a pull request URL and a --repo that is a folder; anything else is an
`ERROR:` line and exit 1 before any gh call. With --task DIR (a task folder) they, and ack, fill in everything else
themselves: the PR (--pr picks one when several are open), its checkout, the files under DIR/ci/, and the repo's
settings, which they read again with `tempo_config.py ci-rules`. A flag you give wins.
  watch   --task DIR [--pr URL]         the form to use: one plain command, no variable and no pipe
  watch   --pr N [--poll S] [--max S] [--settle S] [--stuck S] [--require NAME]... [--ack FILE] [--known-red FILE]
          [--rules FILE] [--clock FILE]
                                        poll `gh pr view` and `gh pr checks` every --poll seconds (default 60) until
                                        there is something to say, then print one verdict line and exit 0:
                                          GREEN: <url>[; <note>]...   green and quiet, the task may end: every check has
                                                                   passed, no review or comment is unread, and each of
                                                                   pr.reviewers answered the last push. The notes say what
                                                                   is worth telling: `no checks ran`, `red on <base> too:
                                                                   <check>, ...`, `<login> has not answered since the last
                                                                   push (waited 30 min)`, `changes still requested by
                                                                   <login> (read before <time>)`, `behind <base>`, `needs
                                                                   an approving review`, a draft, an ignored red check,
                                                                   `<i> of <n> in GitHub stack <s>`, and `NOT in line with
                                                                   #<n> below it: update <branch> before the stack is
                                                                   merged` when it lacks that PR's last commits
                                          STUCK: <url>; <why>      no check moved for --stuck seconds (default 3600), or
                                                                   checks still run after 6 hours
                                          MERGED: <url>            someone merged it meanwhile
                                          CLOSED: <url>            closed without a merge
                                          CONFLICT: <url>          the PR conflicts with its base (CI does not run): merge state DIRTY
                                                                   or mergeable CONFLICTING
                                          RED: <check>[ (<why>)], ...   a check failed or was cancelled (and not excused,
                                                                   below), and none is pending. `why` says what the base
                                                                   branch shows for it
                                          REVIEW: CHANGES_REQUESTED by <login>, ...[; <n> new comments since <time> (<login> <n>, ...)]
                                                                   a review submitted since the cutoff requests changes
                                          COMMENTS: <n> new since <time> (<login> <n>, ...)
                                                                   new review bodies, inline review comments or PR comments
                                          TIMEOUT: <state>         only with --max: nothing decided within that window
                                          ERROR: <gh error>        gh gave no answer for --stuck seconds (or the whole --max
                                                                   window, two polls or more), or 3 polls in a row failed
                                                                   with a cause no retry heals: not a git repository, Could
                                                                   not resolve to a ..., HTTP 401, 403 (no rate limit) or 404
                                        A draft is watched as a draft. No check at all is an answer of its own, not a green
                                        one: GitHub calls such a PR CLEAN, so it ends `GREEN: ...; no checks ran` only once
                                        the head was seen for --settle seconds (default 120). A name that --require or the
                                        base's rulesets ask for and that never reported is pending instead. A GREEN needs
                                        two looks, 30 seconds apart, on a head seen for --settle seconds: right after a push
                                        GitHub has not queued every check yet.
                                        A PR in a GitHub stack meets the rules of the branch the stack merges into, not of the
                                        branch below it: its required checks are read there. GitHub calls such a PR CLEAN also
                                        when it fell behind the one below it, so the watch asks for the commits itself.
                                        --clock FILE keeps since when the head was seen and a check moved, so a watch that is
                                        started again goes on counting (--task: DIR/ci/watch.json).
                                        Red on the base too: each red check is compared with the last run of the same name on
                                        the head of the PR's base branch. When that one failed as well, and the PR's log names
                                        no failure the base's log lacks, it is named in the GREEN line and not fixed. Failing
                                        tests are compared by name, any other step by all its lines; a commit status has no
                                        log, and the note says `only its result could be compared`. While the base's run
                                        still goes, the check counts as pending, for --stuck seconds at most. What was
                                        found is kept in <checkout>/.tempo/baselines/base-red.json for every task of the
                                        repo, until the base branch moves or the check passes there (see `base-red`).
                                        A cancelled check is excused (read as skipped) when another entry of the same name was
                                        not cancelled, or when required names are known and it is not one: the --require
                                        names plus the required_status_checks of the base's rulesets
                                        (`gh api .../rules/branches/<base>`). The GREEN line then has the note `cancelled, not
                                        required: <check>, ...`. No name known: cancelled is red.
                                        --require names a check that must report before a verdict: until it
                                        appears it counts as pending (a commit status such as ai-review shows
                                        up only when its run ends). A value may hold several names split by
                                        commas or spaces: `--require ci-gate,ai-review` is two checks.
                                        When a watch ends STUCK or TIMEOUT with every reported check finished and a required
                                        name never seen, a `WARN: ... never reported` line comes first (is the name
                                        misspelled?); the verdict is the last line.
                                        Reviews and comments: once no check is pending (and on a --max window's
                                        last poll, and at MERGED or CLOSED) it also reads the PR's reviews
                                        (`gh api .../pulls/N/reviews`), inline review comments (`.../pulls/N/comments`)
                                        and PR comments (`.../issues/N/comments`), all of the repository and server in the
                                        PR's own URL. New means after the cutoff: the
                                        time in --ack FILE (what TEMPO already read and handled, written by `ack`);
                                        no FILE yet, everything counts. A new commit never moves it: a comment that
                                        came during a CI round is new until acked. A changes request submitted before
                                        the cutoff (so acked) that still stands is not new: TEMPO handled it, and
                                        the GREEN line names it. TEMPO's own comments do
                                        not count: a body holding `<!-- qa-evidence ` (the QA comment, 3.12.2) or
                                        `<!-- agent-reply -->` (every other comment TEMPO posts), or a one-line slash
                                        command such as `/code-review`. RED wins over REVIEW and COMMENTS (the CI round's
                                        `collect` reads them too); REVIEW and COMMENTS win over GREEN. At MERGED or
                                        CLOSED, a `REVIEW-OPEN: <what is open>` line comes before the verdict when a
                                        changes request still stands or comments since the cutoff were never read, and
                                        `WARN: reviews not read: <gh error>` when they could not be read.
                                        --known-red FILE lists more checks (one name per line) that fail on the base too; a
                                        task of TEMPO 0.54.0 or older may have one. A missing FILE lists none.
                                        --rules FILE is what `tempo_config.py ci-rules --out FILE` wrote: this repo's
                                        pr.ignored_checks, pr.required_checks, pr.reviewers, pr.reviewer_wait_minutes and pr.open_findings
                                        (a missing FILE sets none; one that cannot be read is an ERROR).
                                        An ignored check is never waited on and never red; one that failed is named in
                                        the green line (`; ignored red checks: <check>, ...`).
                                        A configured reviewer's verdict is their latest review or PR comment that holds
                                        one: the review state APPROVED or CHANGES_REQUESTED, else the configured text in
                                        the body (`blocked` read first, then `suggestions`, then `approved`). A blocked
                                        verdict counts as a changes request (REVIEW). A comment holding `sha=<40 hex>` is an answer to the
                                        last push only when one of those is the head, whatever its time, and one for another
                                        commit never outranks a verdict on the head. Under open_findings `block` (and in
                                        collect), a reviewer's `approved` comment or COMMENTED review body on the head is not
                                        a new comment. A body is left out in two forms only: it is just the approved text (with
                                        `sha=` or number fields), or its first or last line is an HTML comment that holds
                                        only that (one with `sha=<40 hex>` may also hold a tool name and other `key=value`
                                        fields). Any other body stays a new comment, and prose beside such a line is not read. A CLOSED PR whose head a reviewer blocked ends
                                        `REVIEW: CHANGES_REQUESTED by <login>; the PR was closed, reopen it after the fix`.
                                        With checks settled, a reviewer with no verdict
                                        on the last push is waited on for reviewer_wait_minutes from that push, or
                                        from the last check's end when that is later, other comments held meanwhile so
                                        one round reads them all; past it the GREEN line says who has not answered. It
                                        ends `reviewers: <login> <verdict>, ...`, and MERGED or CLOSED gets a `REVIEWERS:`
                                        line before it. open_findings `list`: the comments of a configured reviewer whose
                                        verdict is not blocked are named in the green line, not a COMMENTS verdict.
                                        The orchestrator runs it as a background Bash command; the spawn guard
                                        allows it by name (the whole command only). --max 100 runs it in the
                                        foreground under the 110 s cap instead.
  base-red --check NAME --why TEXT [--failure NAME]... (--task DIR [--pr URL] | --pr N [--repo DIR])
                                        record by hand that a check is red on the PR's base branch too, for the case the
                                        watch cannot see: a check that runs only on pull requests, or a log it could not
                                        compare. --failure names each failing test shown to fail on the base (the names the
                                        RED line gives); without one the whole check counts. Every watch of the repo reads
                                        it for 24 hours, or until the check passes on the base.
  base-red --list [--repo DIR]          the recorded ones, one `BASE-RED: <base> <check>  <why>` line each, else `BASE-RED: none`
  settle  --pr URL|N [--repo DIR] [--pr URL2|M [--repo DIR2]]... [--poll S] [--max S] [--grace S]
                                        the end-of-run check for a task with one or several PRs (orchestrator 3.12.3):
                                        poll every OPEN PR until none has a check pending (a PR merged or closed
                                        is not waited on), then print per PR one line and per red check one line:
                                          PR <n> <url>: OPEN|MERGED|CLOSED  base <branch>  green <g>  pending <p>  red <r>[  none configured]
                                          RED <n> <check>: NEW (<why>)            passes on the PR's own base branch
                                          RED <n> <check>: PRE-EXISTING (<why>)   fails on the PR's own base branch too
                                          RED <n> <check>: UNKNOWN (<why>)        cannot be compared: the base's run is still
                                                                                   going, the base has no check of that name
                                                                                   (a workflow that runs only on pull requests:
                                                                                   nothing shows the failure is new), or the
                                                                                   lookup failed
                                        and last one verdict line:
                                          SETTLED: <k> PRs, none pending; red: <new> new, <pre> pre-existing, <unknown> unknown
                                          TIMEOUT: pending <n>: <checks>; ...      --max (default 3600) ended first: run it again
                                        A PR that reports no check at all is waited on for --grace seconds (default 120)
                                        from the first poll, then listed with `none configured`: no checks is not a pending one.
                                        Pass each PR's URL as --pr: gh then reads the right repository from anywhere, and the
                                        base is looked up in the repository of the PR's own URL (`repos/<owner>/<name>/commits/
                                        <base>`), never the folder's. --repo pairs with --pr in order (one --repo serves every
                                        PR; none: this folder) and is only the folder gh runs in.
                                        It reads checks only: `watch` reads reviews and comments.
                                        Like `watch` it runs as a background Bash command (the spawn guard allows it by name, the
                                        whole command only); --max 100 runs it in the foreground under the 110 s cap instead.
  reviewers --pr URL|N [--repo DIR] [--rules FILE]
                                        one look for the end-of-run report: `REVIEWER <login>: <verdict> (<time>)` per
                                        configured reviewer (`not answered since the last push`, with the earlier verdict
                                        when there is one), `OPEN <path>:<line> <login>: <first line>  <url>` per review
                                        thread nobody resolved, whoever opened it, TEMPO's own left out, and last
                                        `REVIEWERS: blocked <n>  unanswered <n>  open findings <n>`.
  collect --pr N --out FILE [--lines N] [--artifact NAME] [--ack FILE] [--rules FILE]
                                        write the evidence of the red checks to FILE: the last --lines lines
                                        (default 80) of `gh run view --log-failed` per failed job, after up to
                                        20 failure lines (test failures, `##[error]`) the cut would drop, and the
                                        CRITICAL and HIGH findings of the review JSON in the artifact NAME
                                        (default ai-review) of the review's run: only the run in the review check's
                                        link when it has one; else runs on the PR head, then the newest
                                        pull_request_target run (recorded on the base, not the head) whose
                                        title is the PR's. Prints
                                        `CI: FILE  FAILED: <n>  BLOCKING: <n>  NO-EVIDENCE: <checks or NIL>  CANCELLED: <n>
                                        REVIEW: <logins requesting changes, or NIL>  COMMENTS: <n>|UNKNOWN  UNTIL: <time>|NIL`
                                        (one line). FILE also gets a section with every review and comment watch counts
                                        (cutoff and --ack as in watch), each with its author, time, place and body (its
                                        last --lines lines). UNTIL is the newest time read: pass it to `ack` once each
                                        one is handled.
                                        A job that cancelled its own run after a failed step (a fail-fast step)
                                        still gives that step's log, read through the job's steps (the job log from
                                        that step's own header to its exit-code line or the next step's header, a
                                        composite action's inner steps included, not a passing step that ended in
                                        the same second), under a
                                        `- failed step:` line: that job failed on its own. A job cancelled
                                        with no failed step of its own counts under CANCELLED, not NO-EVIDENCE,
                                        unless no check in the round failed on its own (a runner died).
                                        Each read gh fails (the failed log, the job's steps, its whole log) is tried
                                        once more; only a second failure writes `- log not read: <error>` and counts
                                        the check under NO-EVIDENCE, never under CANCELLED.
  ack (--file FILE | --task DIR [--pr URL]) --until TIME          record that the reviews and comments up to TIME (collect's UNTIL) are handled:
                                        writes TIME to FILE unless FILE already holds a later one. Prints `ACK: <time>`.
  approvals --base BRANCH              how many approving reviews a PR into BRANCH needs, from the branch's rulesets
                                        (`gh api repos/{owner}/{repo}/rules/branches/BRANCH`, readable by anyone who
                                        can read the repo) and its classic protection (needs admin). Prints one line:
                                          APPROVALS: <n>  FROM: rules|protection   n reviews required (the highest)
                                          APPROVALS: 0                             none required
                                          APPROVALS: 0 CODE-OWNER: only for owned paths
                                                                                   no count, but a code owner must approve
                                                                                   a change to a path CODEOWNERS names
                                          APPROVALS: UNKNOWN  WHY: <gh error>      none found, and the rulesets or the
                                                                                   protection could not be read
                                        CODEOWNERS is not read.
                                        TEMPO's reviewers never approve on GitHub, so n above 0 means the merge waits on a person's.
  required --base BRANCH --need NAME [--repo DIR]
                                        whether BRANCH itself requires the check NAME, by its rulesets or its classic
                                        protection (read as in approvals). Prints one line:
                                          REQUIRED: YES                            one of the two names it
                                          REQUIRED: NO                             both were read and neither does
                                          REQUIRED: UNKNOWN <gh error>             not found, and one could not be read
  snapshot --pr URL [--repo DIR] [--pr URL2 [--repo DIR2]]... [--json]
                                        one look at each PR, no wait and no write: `gh pr view` and `gh pr checks`, a few PRs
                                        at a time (cancelled checks excused as in watch, so with a cancelled one it also reads
                                        the base's rulesets). Read by tempo_dash.py (the dashboard's Open PRs strip, `tempo_dash.py prs`)
                                        and `tempo_state.py pr <dir> refresh`. Prints per PR one line
                                          PR <url>: <state>[ draft]  merge <mergeStateStatus>[ conflicting]  review <reviewDecision|NONE>  green <g>  pending <p>  red <r>
                                          UNVERIFIED <url>: <gh error>          gh did not answer for that PR
                                        and last `SNAPSHOT: asked <n>  answered <m>`. --json prints instead one object:
                                        {"at", "asked", "answered", "prs": {url: {state, isDraft, mergeStateStatus, mergeable, reviewDecision,
                                        baseRefName, headRefOid, checks: {pass, fail, pending, skipping}, red: [names], error}}};
                                        an entry gh did not answer holds only `error`. answered 0 with asked above 0 is a failure
                                        of gh itself (auth, network), not a PR state. --repo pairs with --pr as in settle.
Exit 0 ok, 1 gh failed or usage error.
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

BLOCKING = ("CRITICAL", "HIGH")
# the forms of --pr for watch, collect and reviewers: N, #N, or a pull request URL (with any trailing path, query or fragment)
PR_ARG = re.compile(r"#?[0-9]+|https?://[^/\s]+/[^/\s]+/[^/\s]+/pull/[0-9]+(?:[/?#]\S*)?")
# gh causes that the next poll cannot heal; anything else (timeout, network, 5xx, rate limit) is worth another try
PERMANENT = ("not a git repository", "Could not resolve to a", "HTTP 401", "HTTP 404")


def permanent(e):
    """A gh failure of a read that no later poll heals: PERMANENT, or a 403 that is no rate limit (a token without access)."""
    text = str(e)
    return any(c in text for c in PERMANENT) or ("HTTP 403" in text and not re.search(r"rate limit|abuse", text, re.I))


MARKER = re.compile(r"sha=([0-9a-f]{40})(?![0-9a-f])", re.IGNORECASE)  # the commit a reviewer's comment speaks about
RUN_LINK = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")


def gh_run(cwd, *args, timeout=120):
    """(exit code, stdout, stderr) of one gh call. Raises OSError (no gh) or subprocess.TimeoutExpired."""
    # gh writes UTF-8 whatever the console code page says; a stream it left empty can come back as None (Windows)
    r = subprocess.run(["gh", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout or "", r.stderr or ""


GH_HINT = re.compile(r"(?i)^(try authenticating|to get started|alternatively|to authenticate|to re-?authenticate)|gh auth (login|refresh)")


def gh_cause(text):
    """The line of gh's error output that says what went wrong: one starting with HTTP (`HTTP 401: Bad credentials`),
    else the first non-empty line that is not one of gh's hints (`Try authenticating with:  gh auth login`), else the
    first non-empty line. None when there is none (#192: the last line was gh's hint, and the cause was lost)."""
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    return (next((x for x in lines if x.startswith("HTTP")), None)
            or next((x for x in lines if not GH_HINT.search(x)), None)
            or (lines[0] if lines else None))


def gh_error(args, code, out, err):
    cause = gh_cause(err) or gh_cause(out) or f"exit {code}"
    return RuntimeError(f"gh {args[0]} {args[1] if len(args) > 1 else ''}: {cause}")


def gh(cwd, *args, ok=(0,), timeout=120):
    code, out, err = gh_run(cwd, *args, timeout=timeout)
    if code not in ok:
        raise gh_error(args, code, out, err)
    return out


def pr_view(cwd, pr, timeout=120, reviews=False):
    """`gh pr view` as JSON. reviews=True also asks for the PR's `reviews` (the fleet's PR look reads them when
    reviewDecision is empty); the watch never does, so its payload stays small."""
    fields = "state,isDraft,mergeStateStatus,mergeable,headRefOid,url,title,reviewDecision,baseRefName" + (",reviews" if reviews else "")
    return json.loads(gh(cwd, "pr", "view", str(pr), "--json", fields, timeout=timeout))


def pr_checks(cwd, pr, timeout=120):
    """The PR's checks: [] when gh says it has none ("no checks reported on the '<branch>' branch", exit 1). Any other
    failure raises, even exit 1 with nothing printed (bad credentials, an HTTP 5xx, a rate limit): that is no answer,
    not "no checks". gh with --json exits 0 whatever the checks say; JSON on stdout under exit 1 or 8 (gh without
    --json: a check failed, checks pending) is still read."""
    args = ("pr", "checks", str(pr), "--json", "name,state,bucket,link,workflow,startedAt,completedAt")
    code, out, err = gh_run(cwd, *args, timeout=timeout)
    if code in (0, 1, 8) and out.strip():
        return json.loads(out)
    if "no checks" in err.lower():
        return []
    if code == 0:
        return []
    raise gh_error(args, code, out, err)


def required_names(values):
    """Each --require value split on commas and whitespace: `--require ci-gate,ai-review` names two checks."""
    names = []
    for v in values or ():
        names += [n for n in re.split(r"[,\s]+", v) if n and n not in names]
    return names


def missing_required(checks, require=()):
    """Required names that never reported, once every check that did report has finished: likely misspelled."""
    if not checks or any(c.get("bucket") == "pending" for c in checks):
        return []
    seen = {c.get("name") for c in checks}
    return [n for n in require if n not in seen]


def with_required(checks, require=()):
    """The checks plus a pending entry for each required check that has not reported yet."""
    seen = {c.get("name") for c in checks}
    return checks + [{"name": n, "bucket": "pending"} for n in require if n not in seen]


def rule_contexts(repo, base, cwd=None, host=()):
    """The check names the rulesets of the branch `base` require; raises when they cannot be read."""
    rules = gh_list(cwd, f"{repo}/rules/branches/{quote(base, safe='/')}", *host)
    return [c["context"] for r in rules if r["type"] == "required_status_checks"
            for c in (r.get("parameters") or {}).get("required_status_checks") or []]


# what a read of the rulesets or the protection raises when it gives no answer
UNREAD = (OSError, RuntimeError, ValueError, AttributeError, KeyError, TypeError, subprocess.TimeoutExpired)


def required_checks(repo, base, cwd=None, host=()):
    """The check names the rulesets of the branch `base` require (`repo` and `host` as repo_api returns them), possibly
    none; None when they cannot be read."""
    if not base:
        return None
    try:
        return rule_contexts(repo, base, cwd, host)
    except UNREAD:
        return None


def excuse_cancelled(checks, required, contexts=(), ignored=()):
    """(checks, names): each cancelled check that says nothing about the PR read as skipped, and the names of those
    excused because they are not required. A cancelled entry is excused when another entry of its name was not cancelled,
    or when required names are known (`required` not empty) and it is not one. With one excused that way and nothing
    failed or cancelled left, each name of `contexts` (the branch rules') that has not reported is pending, unless
    ignored: the PR is not green before it reports."""
    others = {c.get("name") for c in checks if c.get("bucket") != "cancel"}
    out, names = [], []
    for c in checks:
        name = c.get("name")
        if c.get("bucket") == "cancel" and (name in others or (required and name not in required)):
            if name not in others and name not in names:
                names.append(name)
            c = {**c, "bucket": "skipping"}
        out.append(c)
    if names and not any(c.get("bucket") in ("fail", "cancel") for c in out):
        out = with_required(out, [n for n in dict.fromkeys(contexts) if n not in ignored])
    return out, names


def stack_of(cwd, head, cache):
    """The open GitHub stack the PR is in, as tempo_stack.py reads it: {number, base, pull_requests}. None outside of one, or
    when nobody can say. An answer is kept in `cache` until the PR's head or base moves."""
    import tempo_stack
    key = ("stack", head.get("url"), head.get("headRefOid"), head.get("baseRefName"))
    if key not in cache:
        try:
            found = tempo_stack.stack_of(tempo_stack.Ctx(cwd, head.get("url")), int(pr_label(head.get("url"))))
            cache[key] = found if found and found.get("open") and found["base"]["ref"] and found["pull_requests"] else None
        except tempo_stack.Stop as e:
            if e.code != 9:  # 9: the repository has no stacks
                return None
            cache[key] = None
        except tempo_stack.BROKEN:
            return None
    return cache[key]


def stack_notes(cwd, head, cache):
    """What a GREEN line says of the PR's place in a GitHub stack, and whether it holds the open PR below it. The stack is read
    anew: a push to a lower PR moves neither the head nor the base of this one."""
    fresh = {}
    stack = stack_of(cwd, head, fresh)
    if not fresh and stack_of(cwd, head, cache):
        return ["its place in its GitHub stack could not be read, nor whether it is in line with the PR below it"]
    cache.update(fresh)
    if not stack:
        return []
    prs, number = stack["pull_requests"], int(pr_label(head.get("url")))
    at = next((i for i, p in enumerate(prs) if p.get("number") == number), None)
    if at is None:
        return []
    notes = [f"{at + 1} of {len(prs)} in GitHub stack {stack.get('number')}"]
    low = next((p for p in reversed(prs[:at]) if not p.get("merged_at")), None)
    if low:
        key = ("line", low["head"]["sha"], head.get("headRefOid"))
        if key not in cache:
            repo, host = repo_api(head.get("url"))
            try:
                cache[key] = json.loads(gh(cwd, "api", *host, f"{repo}/compare/{key[1]}...{key[2]}")).get("status") in ("ahead", "identical")
            except UNREAD:
                return notes + [f"whether it is in line with #{low['number']} below it could not be read"]
        if not cache[key]:
            notes.append(f"NOT in line with #{low['number']} below it: update {next(p['head']['ref'] for p in prs[at:])} before the stack is merged")
    return notes


def base_contexts(cwd, head, cache):
    """The check names the rulesets of the PR's base require, [] when they cannot be read: for a PR in a GitHub stack, of the
    branch the stack merges into. A read that succeeds is kept in `cache` per base."""
    base = head.get("baseRefName")
    base = (stack_of(cwd, head, cache) or {"base": {"ref": base}})["base"]["ref"]
    contexts = cache.get(base)
    if contexts is None:
        repo, host = repo_api(head.get("url"))
        contexts = required_checks(repo, base, cwd, host)
        if contexts is not None:
            cache[base] = contexts
    return contexts or []


def excuse_on_base(cwd, head, checks, cache, require=(), ignored=()):
    """excuse_cancelled with the required names of the PR's own base: `require` plus what its branch rules list. The rules
    are read only when a check is cancelled, and a read that succeeds is kept in `cache` per base."""
    if not any(c.get("bucket") == "cancel" for c in checks):
        return checks, []
    contexts = base_contexts(cwd, head, cache)
    return excuse_cancelled(checks, {*require, *contexts}, contexts, ignored)


def verdict(pr, checks):
    """(KIND, text) once the PR ended or its checks need TEMPO, else None: still running, or green (`quiet_notes`)."""
    url = pr.get("url") or ""
    if pr.get("state") == "MERGED":
        return "MERGED", url
    if pr.get("state") == "CLOSED":
        return "CLOSED", url
    if pr.get("mergeStateStatus") == "DIRTY" or pr.get("mergeable") == "CONFLICTING":  # GitHub runs no pull_request workflow on a conflicting PR
        return "CONFLICT", url
    red = [c["name"] for c in checks if c.get("bucket") in ("fail", "cancel")]
    if red and not any(c.get("bucket") == "pending" for c in checks):  # one round reads every check's verdict
        return "RED", ", ".join(red)
    return None


def waiting(checks):
    pending = [c["name"] for c in checks if c.get("bucket") == "pending"]
    red = [c["name"] for c in checks if c.get("bucket") in ("fail", "cancel")]
    if pending or not checks:
        return "pending " + (", ".join(pending) or "(no checks reported yet)") + (f"; red so far: {', '.join(red)}" if red else "")
    return "green"


OURS = ("<!-- qa-evidence ", "<!-- agent-reply -->")  # the QA comment (tempo_evidence.py) and every other TEMPO comment


def ours(body):
    """A comment TEMPO posted: it carries one of its markers, or it is a one-line slash command (`/code-review`)."""
    b = (body or "").strip()
    return any(m in b for m in OURS) or (b.startswith("/") and "\n" not in b and len(b) < 80)


def utc(t):
    """An ISO time as `YYYY-MM-DDTHH:MM:SSZ` in UTC, so times compare as strings; '' when unreadable."""
    try:
        d = datetime.fromisoformat(str(t or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gh_list(cwd, path, *more):
    """Every item of a paginated REST list: `gh api --paginate` prints one JSON array per page, back to back."""
    out, items, dec, i = gh(cwd, "api", path, "--paginate", *more).strip(), [], json.JSONDecoder(), 0
    while i < len(out):
        obj, i = dec.raw_decode(out, i)
        items += obj if isinstance(obj, list) else [obj]
        while i < len(out) and out[i].isspace():
            i += 1
    return items


def read_ack(path):
    try:
        return utc(Path(path).read_text(encoding="utf-8").strip()) if path else ""
    except OSError:
        return ""


def cutoff(ack=None):
    """New means after this: the time TEMPO last recorded with `ack`, and only that. A new commit (a fix, a rebase, a
    fold) never moves it: a comment that came while TEMPO fixed a red check was never read, whatever the head's date.
    No ack yet: every review and comment counts."""
    return read_ack(ack)


RULES = {"ignored_checks": [], "required_checks": [], "reviewers": [], "reviewer_wait_minutes": 30, "open_findings": "block"}


def read_rules(path):
    """The repo's CI-WAIT rules (`tempo_config.py ci-rules --out FILE`); none set when there is no file. A file that is
    there and is not JSON raises: rules that silently do not apply would call a blocked PR green."""
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
    except FileNotFoundError:
        got = {}
    except ValueError as e:
        raise ValueError(f"--rules {path} is not JSON: {e}") from e
    if not isinstance(got, dict):
        raise ValueError(f"--rules {path} is not a JSON object")
    return {**RULES, **{k: v for k, v in got.items() if v is not None}}


def skip_ignored(checks, names):
    """The checks with each ignored one read as skipped, whatever its state, and the names of those that failed."""
    red = [c.get("name") for c in checks if c.get("name") in names and c.get("bucket") in ("fail", "cancel")]
    return [{**c, "bucket": "skipping"} if c.get("name") in names else c for c in checks], red


def same_login(a, b):
    """Logins compare without case, and a bot's `name[bot]` (REST) is its `name` (GraphQL, the config)."""
    plain = lambda s: str(s or "").lower().removesuffix("[bot]")
    return plain(a) == plain(b)


def text_verdict(rule, body):
    """blocked, suggestions or approved when the body holds one of the reviewer's texts for it (case ignored), else ''.
    Blocked is read first and approved last: `Approved with suggestions` holds `Approved` too."""
    low = (body or "").lower()
    return next((w for w in ("blocked", "suggestions", "approved") if any(t.lower() in low for t in rule.get(w) or [])), "")


# A reviewer's approval body is left out of the new comments only in one of two fixed forms: the body is the approval
# alone, or its first or last line is an HTML comment holding only that. Prose is never read for what it means.
SHA_FIELD = re.compile(r"sha=[0-9a-f]{40}")
FIELD = re.compile(r"([a-z0-9_-]+)=(.+)")


def words(text):
    """The words approval texts and bodies compare by: lower case, `<!--` and `-->` as spaces, each word without its
    Markdown emphasis, heading mark, check mark and closing `.` or `!`. No other sign is markup."""
    got = (text or "").lower().replace("<!--", " ").replace("-->", " ").split()
    return [w for w in (x.lstrip("*_#\u2705").rstrip("*_.!\u2705") for x in got) if w]


def without_fields(found, want, machine=False):
    """`found` without the fields that may stand beside the approval text `want`: `sha=<40 hex>` and number fields, on a
    machine line any `name=value`. A name the text itself uses is never a field."""
    used = {w.split("=", 1)[0] for w in want if "=" in w}

    def field(w):
        m = FIELD.fullmatch(w)
        return bool(m) and m[1] not in used and bool(
            machine or SHA_FIELD.fullmatch(w) or (m[2].isascii() and m[2].isdigit()))

    return [w for w in found if not field(w)]


def plain_approval(rule, body):
    """Whether the body is a plain approval: (1) whole, its words are one approval text and fields; or (2) marked, its
    first or last line is an HTML comment whose words are that, with or without one name in front. In doubt: False."""
    wanted = [w for w in map(words, rule.get("approved") or []) if w]
    whole = words(body)
    if any(without_fields(whole, want) == want for want in wanted):
        return True
    login = str(rule.get("login") or "").lower().removesuffix("[bot]")
    lines = [x.removesuffix("\r") for x in (body or "").split("\n")]
    filled = [i for i, x in enumerate(lines) if x.strip()]
    for i in dict.fromkeys(filled[:1] + filled[-1:]):
        line, above = lines[i], "\n".join(lines[:i])
        if not (line.startswith("<!--") and line.find("-->") == len(line) - 3):
            continue
        if "```" in above or "~~~" in above or above.rfind("<!--") > above.rfind("-->"):  # it may sit in code or a comment
            continue
        found = words(line)
        machine = any(SHA_FIELD.fullmatch(w) for w in found)  # written by a tool: a tool name and any fields
        names = [m[1] for m in map(FIELD.fullmatch, found) if m]
        if machine and len(names) != len(set(names)):
            continue
        other = " ".join(words("\n".join(lines[:i] + lines[i + 1:])))
        for want in wanted:
            if " ".join(want) in other or any(w.split("=", 1)[0] + "=" in other for w in want if "=" in w):
                continue  # the rest of the body speaks of the same verdict
            kept = without_fields(found, want, machine)
            if kept == want:
                return True
            if kept[1:] == want:
                name = kept[0]
                if login and name.removesuffix(":").removesuffix("[bot]") == login:
                    return True
                if machine and "=" not in name and any(c in name for c in "-_/:"):
                    return True
    return False


VERDICT_TEXT = {"blocked": "blocked", "suggestions": "approved with suggestions", "approved": "approved",
                "commented": "commented, no verdict"}


def comment_current(body, when, head_sha, pushed):
    """(whether a comment speaks about the head, whether it is marked for another commit). A `sha=<40 hex>` marker
    decides, whatever the comment's time; without one, a comment after the last push does."""
    shas = {m.lower() for m in MARKER.findall(body or "")}
    if shas:
        current = str(head_sha or "").lower() in shas
        return current, not current
    return bool(pushed) and when > pushed, False


def reviewer_states(rules, reviews, comments, head_sha, pushed):
    """Per configured reviewer {login, verdict, when, current, blocked_head}: their latest review or PR comment that holds a verdict, and
    whether they answered the last push: a review of the head commit, or a comment after the push (`pushed` '' = unknown,
    so no comment counts). A comment with a `sha=` marker answers only for that commit (comment_current), and one marked
    for another commit never outranks a verdict on the head. A standing CHANGES_REQUESTED review is blocked whatever a comment says later. With no texts
    configured for a reviewer, any review or comment of theirs is an answer (`commented`), which never hides a verdict
    given on the same head, nor a blocked one. blocked_head: the block itself speaks about the head (the standing
    review is of it, or the latest verdict given on it is blocked), not only some answer of a reviewer who blocks."""
    out = []
    for rule in rules["reviewers"]:
        texts, got, standing = any(rule.get(w) for w in ("blocked", "suggestions", "approved")), [], ("", "", False)
        for r in reviews:
            if not same_login(login(r), rule["login"]) or ours(r.get("body")):
                continue
            state, when = r.get("state"), utc(r.get("submitted_at"))
            v = {"APPROVED": "approved", "CHANGES_REQUESTED": "blocked"}.get(state)
            if v == "approved" and text_verdict(rule, r.get("body")) == "suggestions":
                v = "suggestions"
            if state == "COMMENTED":
                v = text_verdict(rule, r.get("body")) or (None if texts else "commented")
            sha = r.get("commit_id")
            on_head = sha == head_sha if sha and head_sha else bool(pushed) and when > pushed
            if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                standing = max(standing, (when, state, on_head))
            if v:
                got.append((when, v, on_head, False))
        for c in comments:
            if same_login(login(c), rule["login"]) and not ours(c.get("body")):
                when = utc(c.get("updated_at") or c.get("created_at"))
                v = text_verdict(rule, c.get("body")) or (None if texts else "commented")
                if v:
                    got.append((when, v, *comment_current(c.get("body"), when, head_sha, pushed)))
        if any(g[2] for g in got):
            got = [g for g in got if not g[3]]
        said = [g for g in got if g[1] != "commented"]
        best = max(said, key=lambda g: g[0]) if said else None
        answers = [g for g in got if g[2]]
        if standing[1] == "CHANGES_REQUESTED":
            best = (standing[0], "blocked", bool(answers))
        elif answers and not (best and (best[2] or best[1] == "blocked")):
            best = max(answers, key=lambda g: g[0])
        elif not best and got:
            best = max(got, key=lambda g: g[0])
        when, verdict_, current = best[:3] if best else ("", "", False)
        blocked_head = verdict_ == "blocked" and current
        if standing[1] == "CHANGES_REQUESTED":
            latest = max((g for g in answers if g[1] != "commented"), key=lambda g: g[0], default=None)
            blocked_head = standing[2] or bool(latest and latest[1] == "blocked")
        out.append({"login": rule["login"], "verdict": verdict_, "when": when, "current": current,
                    "blocked_head": blocked_head})
    return out


def repo_api(url):
    """(`repos/<owner>/<repo>` of a PR url, its --hostname arguments): the PR's own repository and server, not the folder's."""
    m = re.match(r"https?://([^/]+)/([^/]+/[^/]+)/pull/\d+", url or "")
    if not m:
        return "repos/{owner}/{repo}", []
    return f"repos/{m[2]}", [] if m[1] == "github.com" else ["--hostname", m[1]]


def check_times(checks, field):
    """The checks' startedAt or completedAt, the empty and zero dates left out."""
    return [t for t in (utc(c.get(field)) for c in checks) if t > "2000"]


def pushed_at(cwd, pr, head, checks=()):
    """When the PR's head reached GitHub: the repository's activity log (a push, a force push, the branch's creation).
    Without it (a fork's branch, an older GitHub Enterprise), the later of the head commit's own date, which can be well
    before the push, and the first check's start; '' when none can be read."""
    sha, (repo, host) = head.get("headRefOid") or "", repo_api(head.get("url"))
    gone = (OSError, RuntimeError, ValueError, AttributeError, subprocess.TimeoutExpired)
    try:
        ref = json.loads(gh(cwd, "pr", "view", str(pr), "--json", "headRefName")).get("headRefName") or ""
        path = f"{repo}/activity?ref={quote('refs/heads/' + ref, safe='/')}&per_page=30"
        for a in json.loads(gh(cwd, "api", path, *host) or "[]"):
            if a.get("after") == sha:
                return utc(a.get("timestamp"))
    except gone:
        pass
    start = min(check_times(checks, "startedAt"), default="")
    try:
        c = json.loads(gh(cwd, "api", f"{repo}/commits/{sha}", *host) or "{}")
        return max(utc(((c.get("commit") or {}).get("committer") or {}).get("date")), start)
    except gone:
        return start


def reviewers_text(states):
    return ", ".join(f"{s['login']} {VERDICT_TEXT[s['verdict']]}" if s["current"] else
                     f"{s['login']} has not answered since the last push"
                     + (f" (before it: {VERDICT_TEXT[s['verdict']]})" if s["verdict"] else "") for s in states)


def login(x):
    return (x.get("user") or {}).get("login") or (x.get("author") or {}).get("login") or "?"


def pr_feedback(cwd, pr, head, ack=None, rules=RULES, pushed=""):
    """What the PR's reviewers said since the cutoff: {cutoff, changes, stale, items, listed,
    until, reviewers}.

    changes: who requests changes in a review submitted after the cutoff (their latest decisive review);
    stale: who still requests changes in a review TEMPO acked (handled in a round or handed to Jorge); items: review bodies, inline comments and PR comments
    after it, TEMPO's own left out, oldest first. A configured reviewer whose latest verdict is blocked requests changes
    whatever the review state says; under open_findings `list`, the items of one whose verdict is not blocked go to
    `listed`. reviewers: reviewer_states."""
    since = cutoff(ack)
    (repo, host), number = repo_api(head.get("url")), pr_label(head.get("url") or pr)
    reviews = gh_list(cwd, f"{repo}/pulls/{number}/reviews", *host)
    inline = gh_list(cwd, f"{repo}/pulls/{number}/comments", *host)
    comments = gh_list(cwd, f"{repo}/issues/{number}/comments", *host)
    latest = {}
    for r in sorted(reviews, key=lambda r: utc(r.get("submitted_at"))):
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[login(r)] = r
    changes = [u for u, r in latest.items() if r["state"] == "CHANGES_REQUESTED" and utc(r.get("submitted_at")) > since]
    stale = [u for u, r in latest.items() if r["state"] == "CHANGES_REQUESTED" and u not in changes]
    states = reviewer_states(rules, reviews, comments, head.get("headRefOid"), pushed)
    for s in states:
        if s["verdict"] == "blocked" and not any(same_login(s["login"], u) for u in changes + stale):
            (changes if s["when"] > since else stale).append(s["login"])
    if head.get("reviewDecision") == "CHANGES_REQUESTED" and not changes and not stale:
        stale = ["(reviewDecision)"]  # GitHub says so though no review read says who: say it anyway
    items = []

    def approval(x, current):
        """A configured reviewer's own plain approval of the head: it says the findings are done, it is not a new one."""
        return rules["open_findings"] == "block" and current and any(
            same_login(login(x), rule["login"]) and text_verdict(rule, x.get("body")) == "approved"
            and plain_approval(rule, x.get("body")) for rule in rules["reviewers"])

    for r in reviews:
        if r.get("state") == "COMMENTED" and approval(r, r.get("commit_id") == head.get("headRefOid")):
            continue
        if r.get("state") in ("COMMENTED", "CHANGES_REQUESTED") and (r.get("body") or "").strip() and not ours(r.get("body")):
            items.append({"kind": f"review ({r['state']})", "author": login(r), "when": utc(r.get("submitted_at")),
                          "where": (r.get("commit_id") or "")[:10], "body": r["body"]})
    for c in inline:
        if not ours(c.get("body")):
            line = c.get("line") or c.get("original_line") or "?"
            items.append({"kind": "inline comment", "author": login(c), "when": utc(c.get("updated_at") or c.get("created_at")),
                          "where": f"{c.get('path') or '?'}:{line}", "body": c.get("body") or ""})
    for c in comments:
        when = utc(c.get("updated_at") or c.get("created_at"))
        if not ours(c.get("body")) and not approval(c, comment_current(c.get("body"), when, head.get("headRefOid"), pushed)[0]):
            items.append({"kind": "comment", "author": login(c), "when": utc(c.get("updated_at") or c.get("created_at")),
                          "where": c.get("html_url") or "", "body": c.get("body") or ""})
    items = sorted((i for i in items if i["when"] > since), key=lambda i: i["when"])
    until = max([i["when"] for i in items] + [utc(latest[u].get("submitted_at")) for u in changes if u in latest]
                + [s["when"] for s in states if s["login"] in changes] or [""])
    listed = []
    if rules["open_findings"] == "list":
        calm = [s["login"] for s in states if s["verdict"] != "blocked"]
        listed = [i for i in items if any(same_login(i["author"], u) for u in calm)]
        items = [i for i in items if i not in listed]
    return {"cutoff": since or "the PR opened", "changes": changes, "stale": stale, "items": items, "listed": listed,
            "until": until, "reviewers": states}


def by_author(items):
    n = {}
    for i in items:
        n[i["author"]] = n.get(i["author"], 0) + 1
    return ", ".join(f"{a} {k}" for a, k in n.items())


def stale_note(fb):
    return f"changes still requested by {', '.join(fb['stale'])} (before {fb['cutoff']})" if fb["stale"] else ""


def review_verdict(fb):
    """(KIND, text) when a review since the cutoff requests changes or new comments came, else None."""
    new = f"{len(fb['items'])} new since {fb['cutoff']} ({by_author(fb['items'])})" if fb["items"] else ""
    if fb["changes"]:
        return "REVIEW", f"CHANGES_REQUESTED by {', '.join(fb['changes'])}" + (f"; {new.replace(' new', ' new comments', 1)}" if new else "")
    if new:
        return "COMMENTS", new
    return None


def open_review(fb):
    """What is still open at a merge or a close: a standing changes request or comments never read."""
    v = review_verdict(fb)
    parts = [f"{v[0]}: {v[1]}"] if v else []
    return "; ".join(parts + ([stale_note(fb)] if fb["stale"] else []))


def read_names(path):
    """Check names from a file, one per line; none when there is no file."""
    try:
        return [n.strip() for n in Path(path).read_text(encoding="utf-8").splitlines() if n.strip()] if path else []
    except OSError:
        return []


def known_red_pass(checks, known):
    """The checks with each known-red one that failed read as passed, and the names of those."""
    hit = [c.get("name") for c in checks if c.get("name") in known and c.get("bucket") in ("fail", "cancel")]
    return [{**c, "bucket": "pass"} if c.get("name") in hit else c for c in checks], hit


# ---------- red on the base branch too

BASE_RED_HOURS = 24  # how long a record made by hand holds while nothing says that the check passes on the base


def base_red_file(cwd):
    """The shared record of the repository `cwd` is a checkout of, in the main checkout: every task and worktree of the
    repo reads the same one. None where no `.tempo/` is."""
    top = Path(cwd or ".").resolve()
    try:
        r = subprocess.run(["git", "-C", str(top), "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20, stdin=subprocess.DEVNULL)
        common = (top / r.stdout.strip()).resolve() if r.returncode == 0 and r.stdout.strip() else None
        top = common.parent if common and common.name == ".git" else top
    except (OSError, subprocess.TimeoutExpired):
        pass
    return top / ".tempo" / "baselines" / "base-red.json" if (top / ".tempo").is_dir() else None


def read_base_red(path):
    try:
        got = json.loads(path.read_text(encoding="utf-8")) if path else {}
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def write_base_red(path, key, record):
    """Set the record of `key` (`<repo> <base> <check>`), or take it off with None. A record that cannot be written costs
    the next task one more look at the base, nothing else."""
    if not path:
        return
    kept = read_base_red(path)
    if record is None and key not in kept:
        return
    kept.pop(key, None)
    if record is not None:
        kept[key] = record
    import tempo_os
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(kept, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tempo_os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)


# what every failed step prints whatever went wrong: it says nothing about the failure
EXIT_LINE = re.compile(r"(?:##\[error\]|\W*(?:error|elifecycle)\W*)?\s*(?:process completed with |command failed with )?"
                       r"exit(?:ed)?(?: with)?(?: code| status):? -?\d+\.?|make(?:\[\d+\])?: \*\*\* .*\bError \d+", re.I)
STEP_HEAD = re.compile(r"^##\[group\]Run .*?^##\[endgroup\]$", re.M | re.S)  # the step's command and environment
VARIES = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|\b(?=[a-f]*\d)[0-9a-f]{7,}\b|\b\d+(?:\.\d+)? ?m?s\b")  # a UUID, a hash, a time
LOG_LINES_MAX = 5000  # a longer log is not compared
BULLETS = ("\u00d7", "\u2717", "\u2716")  # what tempo_baseline.NAMES takes for a failing test, and a linter for a message


def step_failures(text):
    """(failing tests, lines) of one failed step's output: the lines only when it names no test, and without the ones any
    failed step has (a linter often names a problem without the word `error`). Both empty when it says nothing."""
    import tempo_baseline
    names = {n for n in tempo_baseline.failed_names(text)  # ESLint's `\u2716 3 problems` is a total, not a test
             if not tempo_baseline.TOTAL.match(re.sub(r"\b\d+", "#", n))}
    marked = [n for x in text.splitlines() if x.strip()[:1] in BULLETS for n in tempo_baseline.failed_names(x) if n in names]
    if names and names == set(marked):  # some linters mark a message like this, with no file: one more of it is new
        return sorted(n if k == 0 else f"{n} ({k + 1})" for n in names for k in range(marked.count(n))), []
    if names:
        return sorted(names), []
    text = VARIES.sub("0", STEP_HEAD.sub("", text))
    said = tempo_baseline.problems("\n".join(x for x in text.splitlines()
                                             if not EXIT_LINE.fullmatch(x.strip())), every=True)
    return [], sorted(said, key=lambda x: (not tempo_baseline.WRONG.search(x), x)) if len(said) <= LOG_LINES_MAX else []


def log_steps(cwd, slug, link):
    """step_failures of each failed step of an Actions job. None when `link` is no Actions job (a commit status has no
    log), [] when the log could not be read."""
    import tempo_baseline
    m = RUN_LINK.search(link or "")
    if not m or not m.group(2):
        return None
    try:
        log = gh_twice(cwd, "run", "view", "--job", m.group(2), "--log-failed", "-R", slug)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return []
    steps = {}
    for row in log.splitlines():  # job, step, line
        *step, line = row.split("\t", 2)
        steps.setdefault(tuple(step), []).append(re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ?", "", line.lstrip("\ufeff")))
    return [step_failures(tempo_baseline.ANSI.sub("", "\n".join(lines))) for lines in steps.values()]


def log_failures(steps):
    """What the failed steps say, as one list. None without a log, [] when one of them says nothing: a second step's
    failure must not hide behind the first one's tests."""
    if steps is None:
        return None
    said = [names or lines for names, lines in steps]
    return list(dict.fromkeys(x for one in said for x in one)) if all(said) else []


def on_base(cwd, head, check):
    """(whether the red `check` of the PR is the base branch's, why not). It is when the last run on the base failed too and
    the PR's log names no failure that run lacks. None instead of yes or no: the base's run is still going. A yes with a
    text says how little was compared. What the base showed is read from, and kept in, the shared record."""
    slug = (PR_SLUG.search(head.get("url") or "") or [None, None])[1]
    base, name, path = head.get("baseRefName"), check.get("name"), base_red_file(cwd)
    if not slug or not base:
        return False, ""
    key, now = f"{slug} {base} {name}", time.time()
    record = read_base_red(path).get(key) or {}
    try:
        sha = json.loads(gh(cwd, "api", f"repos/{slug}/commits/{quote(base, safe='/')}") or "{}").get("sha") or ""
    except (OSError, RuntimeError, ValueError, AttributeError, subprocess.TimeoutExpired):
        sha = ""
    by_hand = bool(record.get("by_hand")) and now - float(record.get("at") or 0) < BASE_RED_HOURS * 3600
    if by_hand or not (sha and record.get("sha") == sha):
        result, why, link = base_run(cwd, slug, base, name)
        if result == "pass":
            write_base_red(path, key, None)
            return False, ""
        if result == "fail" and not by_hand:
            record = {"sha": sha, "at": now, "why": why, "failures": log_failures(log_steps(cwd, slug, link))}
            if record["failures"] != []:  # a log that could not be read now is asked for again by the next watch
                write_base_red(path, key, record)
        elif not by_hand:
            return (None if result == "pending" else False), why
    steps, there = log_steps(cwd, slug, check.get("link")), record.get("failures")
    here = log_failures(steps)
    if by_hand and not there:
        return True, ""  # the whole check was shown to fail there
    if by_hand and steps is not None and record.get("head") == (head.get("headRefOid") or "?") and not any(names for names, _ in steps):
        return True, ""  # a log that names no test cannot be compared with what was run by hand; it was run for this head
    if here is None:
        return True, "only its result could be compared"  # a commit status has no log
    if not here or not there:
        return False, f"fails on {base} too, but the two logs could not be compared"
    # a name given by hand may carry more of its path than the one the log gives
    bare = (lambda x: re.sub(r" \(\d+\)$", "", x)) if by_hand else (lambda x: x)  # and it says nothing of how often
    new = [x for x in here if not any(y == f or f.endswith("/" + y) for y in {x, bare(x)} for f in there)]
    if new:
        return False, f"fails on {base} too, but new here: {'; '.join(new[:3])}" + (f" and {len(new) - 3} more" if len(new) > 3 else "")
    return True, ""


def excuse_base_red(cwd, head, checks, cache, wait=False):
    """(checks, names, why): with no check pending, each red one that is the base branch's own (on_base) read as passed, the
    names of those, and what to say of a check, excused or not. Two entries of one name are excused only together. With
    `wait`, a check whose run on the base is still going is pending, unless another red one is surely the PR's.
    `cache` holds the answers for this head."""
    red = [c for c in checks if c.get("bucket") in ("fail", "cancel")]
    if not red or any(c.get("bucket") == "pending" for c in checks):
        return checks, [], {}
    said = {}
    for c in red:
        key = (head.get("headRefOid"), c.get("name"), c.get("link"))
        got = cache.get(key) or on_base(cwd, head, c)
        if got[0] is not None:  # a run that still goes is asked for again
            cache[key] = got
        said.setdefault(c.get("name"), []).append(got)
    names = [n for n, got in said.items() if all(yes for yes, _ in got)]
    why = {n: next((w for yes, w in got if w and (n in names or not yes)), "") for n, got in said.items()}
    checks = known_red_pass(checks, names)[0]
    if wait and not any(yes is False for got in said.values() for yes, _ in got):
        checks = [{**c, "bucket": "pending"} if c.get("bucket") in ("fail", "cancel") else c for c in checks]
    return checks, names, {n: w for n, w in why.items() if w}


def base_red_command(cwd, pr, check, why, failures):
    head = pr_view(cwd, pr)
    slug, base = (PR_SLUG.search(head.get("url") or "") or [None, None])[1], head.get("baseRefName")
    path = base_red_file(cwd)
    if not slug or not base or not path:
        raise ValueError(f"{cwd}: no .tempo/ folder there" if slug and base else "the PR's repository or base is unknown")
    write_base_red(path, f"{slug} {base} {check}", {"at": time.time(), "by_hand": True, "why": why, "failures": failures,
                                                          "head": head.get("headRefOid")})
    print(f"BASE-RED: {base} {check}  {why}")
    return 0


def base_red_list(cwd):
    kept = read_base_red(base_red_file(cwd))
    for key, r in kept.items():
        _, base, check = key.split(" ", 2)
        print(f"BASE-RED: {base} {check}  {r.get('why')}" + (f"  ({len(r['failures'])} to compare with)" if r.get("failures") else ""))
    if not kept:
        print("BASE-RED: none")
    return 0


# ---------- the watch

SETTLE_S = 120  # how long a head is seen before a PR with no check, or only finished ones, is believed
SECOND_LOOK_S = 30  # a GREEN is looked at twice, this far apart
STUCK_S = 3600  # with no check moving (or no answer from gh) for this long, the watch ends
WATCH_MAX_S = 6 * 3600  # and it ends here in any case


class Clock:
    """Since when the PR's head was seen and since when no check moved, kept in a file for the next watch of the same PR."""

    def __init__(self, path):
        self.path = Path(path) if path else None
        try:
            self.at = json.loads(self.path.read_text(encoding="utf-8")) if self.path else {}
            self.at = {k: float(self.at[k]) if k in ("seen", "moved", "began") else str(self.at[k]) for k in self.at}
        except (OSError, ValueError, TypeError, AttributeError):
            self.at = {}

    def look(self, head, checks, now):
        sha = str(head.get("headRefOid") or "")
        shape = json.dumps(sorted([str(c.get(k)) for k in ("name", "state", "bucket", "startedAt", "completedAt")] for c in checks))
        shape = hashlib.sha256(shape.encode("utf-8")).hexdigest()
        before = dict(self.at)
        if self.at.get("head") != sha or "seen" not in self.at:
            self.at = {"head": sha, "seen": now, "moved": now, "began": now, "checks": shape}
        elif self.at.get("checks") != shape:
            self.at.update(moved=now, checks=shape)
        if self.path and self.at != before:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.at) + "\n", encoding="utf-8")
            except OSError:
                pass  # the next watch counts from its own start

    def forget(self):  # a verdict was given: the next watch counts anew
        if self.path:
            with contextlib.suppress(OSError):
                self.path.unlink()


def quiet_notes(head, checks, reported, fb, late, wait, base_red, ignored_red, not_required):
    """What a GREEN line adds: everything that is not simply green, and what the reviewers said."""
    base, notes = head.get("baseRefName") or "its base", []
    if not reported:
        notes.append("no checks ran")
    if base_red:
        notes.append(f"red on {base} too: {', '.join(dict.fromkeys(base_red))}")
    if ignored_red:
        notes.append(f"ignored red checks: {', '.join(ignored_red)}")
    if not_required:
        notes.append(f"cancelled, not required: {', '.join(not_required)}")
    if late:
        notes.append(f"{', '.join(late)} has not answered since the last push (waited {wait:g} min)")
    if fb["stale"]:
        notes.append(f"changes still requested by {', '.join(fb['stale'])} (read before {fb['cutoff']})")
    if fb["listed"]:
        notes.append(f"open findings, listed only: {len(fb['listed'])} ({by_author(fb['listed'])})")
    if head.get("reviewDecision") == "REVIEW_REQUIRED":
        notes.append("needs an approving review")
    if head.get("mergeStateStatus") == "BEHIND":
        notes.append(f"behind {base}")
    if head.get("isDraft"):
        notes.append("a draft")
    if fb["reviewers"]:
        notes.append(f"reviewers: {reviewers_text(fb['reviewers'])}")
    return notes


def watch(cwd, pr, poll, max_s=None, require=(), ack=None, known_red=None, rules_file=None, settle_s=SETTLE_S,
          stuck_s=STUCK_S, clock_file=None, on_green=None):
    """on_green(head, notes, base_red): called before a GREEN line is printed (--task records it in the task's state)."""
    rules, pushes, started = read_rules(rules_file), {}, utc(datetime.now(timezone.utc).isoformat())
    require = required_names([*(require or ()), *rules["required_checks"]])
    known, ignored, clock = read_names(known_red), rules["ignored_checks"], Clock(clock_file)
    begin = time.time()
    end = begin + (WATCH_MAX_S if max_s is None else max_s)
    answered, fails, silent, reported = False, 0, begin, None
    lost, contexts, compared = 0, {}, {}  # polls in a row with a permanent failure; the base's required names; on_base
    green_since = None  # the first of two green looks

    def say(kind, text):
        if kind in ("STUCK", "TIMEOUT"):
            missing = missing_required(reported or [], require)
            if missing:  # a hint only: the name still counts as pending
                print(f"WARN: every other check has finished but {', '.join(missing)} never reported; is the name right? "
                      f"reported: {', '.join(c.get('name') or '?' for c in reported)}")
        if kind != "TIMEOUT":
            clock.forget()
        print(f"{kind}: {text}")
        return 0

    while True:
        now = time.time()
        last = now + poll > end
        wait_s, failure, v, green, notes = poll, None, None, False, []
        try:
            reported = pr_checks(cwd, pr)
            head = pr_view(cwd, pr)
            clock.look(head, reported, now)
            checks, ignored_red = skip_ignored(with_required(reported, require), ignored)
            checks, not_required = excuse_on_base(cwd, head, checks, contexts, require, ignored)
            checks, base_red = known_red_pass(checks, known)
            # the base's run of a red check may still go: wait for it, but no longer than for a check of the PR
            checks, more, why_red = excuse_base_red(cwd, head, checks, compared, now - clock.at["moved"] < stuck_s) \
                if head.get("state") == "OPEN" else (checks, [], {})
            base_red += more
            if head.get("state") == "OPEN" and not any(c.get("bucket") in ("pending", "fail", "cancel") for c in checks):
                # a name the base's rulesets require and that never reported: not green, and not "no checks" either
                checks = with_required(checks, [n for n in base_contexts(cwd, head, contexts) if n not in ignored])
            v = verdict(head, checks)
            if v and v[0] == "RED" and why_red:
                v = "RED", ", ".join(n + (f" ({why_red[n]})" if n in why_red else "") for n in dict.fromkeys(
                    c.get("name") for c in checks if c.get("bucket") in ("fail", "cancel")))
            state, answered = waiting(checks), True
            held = [f"{c['name']} {why_red[c['name']]}" for c in checks if c.get("bucket") == "pending" and c.get("name") in why_red]
            state += f" ({'; '.join(dict.fromkeys(held))})" if held else ""
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
            state, fails, failure = f"pending (gh did not answer: {e})", fails + 1, e  # a network blip is no verdict
        else:
            ended = v and v[0] in ("MERGED", "CLOSED")
            busy = any(c.get("bucket") == "pending" for c in checks)
            settled = not busy and (checks or now - clock.at["seen"] >= settle_s)
            if ended or (not v and (settled or last)):  # what the reviewers said, once the checks have had theirs
                sha = head.get("headRefOid")
                try:
                    if rules["reviewers"] and not pushes.get(sha):
                        pushes[sha] = pushed_at(cwd, pr, head, checks)
                    fb = pr_feedback(cwd, pr, head, ack, rules, pushes.get(sha, ""))
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
                    if ended:
                        print(f"WARN: reviews not read: {e}")
                    else:  # unread reviews are not green
                        state, failure = f"pending (reviews not read: {e})", e
                else:
                    if ended:
                        if open_review(fb):
                            print(f"REVIEW-OPEN: {open_review(fb)}")
                        if fb["reviewers"]:
                            print(f"REVIEWERS: {reviewers_text(fb['reviewers'])}")
                        blocked = [s["login"] for s in fb["reviewers"] if s["blocked_head"]]
                        if v[0] == "CLOSED" and blocked:  # a reviewer's gate closed it: the work is not finished
                            v = "REVIEW", f"CHANGES_REQUESTED by {', '.join(blocked)}; the PR was closed, reopen it after the fix"
                    else:
                        v = review_verdict(fb)
                        late, wait = [s["login"] for s in fb["reviewers"] if not s["current"]], rules["reviewer_wait_minutes"]
                        if late and settled and waited(max([pushes.get(sha) or started] + check_times(checks, "completedAt"))) < wait:
                            # a slow reviewer: hold what the others said, so one round reads everything
                            state = f"pending review by {', '.join(late)}"
                            v = v if last and v and v[0] == "REVIEW" else None
                        elif settled and not v:
                            green = True
                            notes = quiet_notes(head, checks, reported, fb, late, wait, [n + (f" ({why_red[n]})" if n in why_red else "") for n in base_red],
                                                 ignored_red, not_required) + stack_notes(cwd, head, contexts)
        if not failure:
            silent = now
        if v:
            return say(*v)
        if green:
            green_since = now if green_since is None else green_since
            state = "; ".join(["green, looked at once"] + notes)
            # GitHub is still working out whether it conflicts: its answer may take a moment, not for ever
            unknown = "UNKNOWN" in (head.get("mergeStateStatus"), head.get("mergeable")) and now - green_since < settle_s
            if now > green_since and now - clock.at["seen"] >= settle_s and not unknown:
                if on_green:
                    on_green(head, notes, base_red)
                return say("GREEN", "; ".join([head.get("url") or str(pr)] + notes))
            wait_s = min(poll, SECOND_LOOK_S)
        else:
            green_since = None  # a pending check, a new comment or an unread poll starts the two looks over
        lost = lost + 1 if failure and permanent(failure) else 0
        if lost >= 3:
            return say("ERROR", str(failure))
        if failure and now - silent >= stuck_s:
            return say("ERROR", f"gh did not answer for {(now - silent) / 60:.0f} min: {failure}")
        if not failure and busy and now - clock.at["moved"] >= stuck_s:
            return say("STUCK", f"{head.get('url')}; no check moved for {(now - clock.at['moved']) / 60:.0f} min: {state}")
        if last and not (green and max_s is None):
            if not answered and fails > 1:
                return say("ERROR", f"gh did not answer in the window: {failure}")
            if max_s is None:
                return say("STUCK", f"{pr}; not settled after {(now - begin) / 3600:.0f} h: {state}")
            return say("TIMEOUT", state)
        time.sleep(wait_s)


def waited(since):
    """Minutes since the ISO time `since`."""
    return (datetime.now(timezone.utc) - datetime.fromisoformat(since.replace("Z", "+00:00"))).total_seconds() / 60


THREADS = """query($owner:String!,$name:String!,$number:Int!,$endCursor:String){repository(owner:$owner,name:$name){
pullRequest(number:$number){reviewThreads(first:100,after:$endCursor){pageInfo{hasNextPage endCursor}
nodes{isResolved path line originalLine comments(first:1){nodes{author{login} body url}}}}}}}"""


def open_threads(cwd, head):
    """The PR's review threads nobody resolved, as {where, author, text, url}. TEMPO's own are left out. Only GraphQL says
    which are resolved."""
    m, (_, args) = re.search(r"([^/\s]+)/([^/\s]+)/pull/(\d+)", head.get("url") or ""), repo_api(head.get("url"))
    if not m:
        raise RuntimeError("the PR's repository is unknown")
    out = gh(cwd, "api", "graphql", *args, "--paginate", "-F", f"owner={m[1]}", "-F", f"name={m[2]}", "-F", f"number={m[3]}",
             "-f", f"query={THREADS}").strip()
    found, dec, i = [], json.JSONDecoder(), 0
    while i < len(out):
        page, i = dec.raw_decode(out, i)
        while i < len(out) and out[i].isspace():
            i += 1
        for t in page["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]:
            c = (t["comments"]["nodes"] or [{}])[0]
            if not t["isResolved"] and not ours(c.get("body")):
                text = next((x.strip() for x in (c.get("body") or "").splitlines() if x.strip()), "")
                found.append({"where": f"{t.get('path')}:{t.get('line') or t.get('originalLine') or '?'}", "author": login(c),
                              "text": text[:160], "url": c.get("url") or ""})
    return found


def reviewers(cwd, pr, rules_file=None):
    rules, head = read_rules(rules_file), pr_view(cwd, pr)
    number = pr_label(head.get("url") or pr)
    repo, host = repo_api(head.get("url"))
    states = []
    if rules["reviewers"]:
        states = reviewer_states(rules, gh_list(cwd, f"{repo}/pulls/{number}/reviews", *host),
                                 gh_list(cwd, f"{repo}/issues/{number}/comments", *host),
                                 head.get("headRefOid"), pushed_at(cwd, pr, head, pr_checks(cwd, pr)))
    for s in states:
        late = "" if s["current"] else "not answered since the last push" + (", before it: " if s["verdict"] else "")
        print(f"REVIEWER {s['login']}: {late}{VERDICT_TEXT.get(s['verdict'], '')}" + (f" ({s['when']})" if s["when"] else ""))
    threads = open_threads(cwd, head)
    for t in threads:
        print(f"OPEN {t['where']} {t['author']}: {t['text']}  {t['url']}")
    print(f"REVIEWERS: blocked {sum(s['verdict'] == 'blocked' for s in states)}  "
          f"unanswered {sum(not s['current'] for s in states)}  open findings {len(threads)}")
    return 0


PR_SLUG = re.compile(r"github\.com/([^/\s]+/[^/\s]+)/pull/\d+")


def base_result(cwd, slug, base, check):
    """(result, why) of base_run."""
    return base_run(cwd, slug, base, check)[:2]


def base_run(cwd, slug, base, check):
    """How `check` ended on the head of the base branch of the repo `slug` (owner/name, from the PR's own URL, never from the
    folder gh runs in): ('fail'|'pass', why, link of the failed run), ('pending', why, '') while the base's
    run is still going, or ('unknown', why, '') when the answer cannot be read: the base has no check of that name (a workflow that runs only on pull requests, so nothing says the PR's
    red check is not new), or the lookup failed."""
    if not slug:
        return "unknown", "the PR's repository is unknown", ""
    try:
        runs, out, dec, i = [], gh(cwd, "api", f"repos/{slug}/commits/{base}/check-runs", "--paginate").strip(), json.JSONDecoder(), 0
        while i < len(out):
            obj, i = dec.raw_decode(out, i)
            runs += obj.get("check_runs", []) if isinstance(obj, dict) else []
            while i < len(out) and out[i].isspace():
                i += 1
        hit = [r for r in runs if r.get("name") == check]
        if hit:
            if any(r.get("status") != "completed" or not r.get("conclusion") for r in hit):
                return "pending", f"still running on {base}", ""
            bad = next((r for r in hit if r.get("conclusion") in ("failure", "timed_out", "startup_failure")), None)
            if bad:
                return "fail", f"fails on {base}", str(bad.get("details_url") or bad.get("html_url") or "")
            if any(r.get("conclusion") in ("cancelled", "action_required", "stale") for r in hit):
                return "unknown", f"did not finish on {base}", ""
            return "pass", f"passes on {base}", ""
        st = json.loads(gh(cwd, "api", f"repos/{slug}/commits/{base}/status") or "{}")
        hit = [s for s in st.get("statuses", []) if s.get("context") == check]
        if hit:
            state = hit[0].get("state")
            if state in ("failure", "error"):
                return "fail", f"fails on {base}", ""
            return ("pass", f"passes on {base}", "") if state == "success" else ("pending", f"still {state} on {base}", "")
        return "unknown", f"{base} has no check named {check}, so it cannot be compared", ""
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        return "unknown", f"could not read {base}: {e}", ""


def pr_label(pr):
    m = re.search(r"(\d+)\s*$", str(pr))
    return m.group(1) if m else str(pr)


def settle(targets, poll, max_s, grace=120, rules_files=()):
    """Wait until no OPEN PR of targets [(cwd, pr)] has a check pending, then report each red check against its PR's own base.
    A PR that reports no check at all is waited on for `grace` seconds from the first poll, then reported as having none.
    rules_files: one --rules file per target, for its pr.ignored_checks: never waited for, never red, named in the PR's line."""
    names = [read_rules(f)["ignored_checks"] for f in rules_files] or [[] for _ in targets]
    start = time.time()
    end, rows = start + max_s, []
    while True:
        rows, pending, last = [], [], time.time() + poll > end
        for (cwd, pr), skip in zip(targets, names):
            try:
                head, (checks, ignored) = pr_view(cwd, pr), skip_ignored(pr_checks(cwd, pr), skip)
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
                rows.append((cwd, pr, None, [], [], f"gh did not answer: {e}")); pending.append(f"{pr_label(pr)}: (gh did not answer)")
                continue
            rows.append((cwd, pr, head, checks, ignored, None))
            if head.get("state") == "OPEN":
                wait = [c.get("name") or "?" for c in checks if c.get("bucket") == "pending"]
                if wait or (not checks and time.time() - start < grace):
                    pending.append(f"{pr_label(pr)}: {', '.join(wait) or '(no checks reported yet)'}")
        if not pending or last:
            break
        time.sleep(poll)
    counts = {"new": 0, "pre": 0, "unknown": 0}
    for cwd, pr, head, checks, ignored, err in rows:
        if head is None:
            print(f"PR {pr_label(pr)}: UNKNOWN  ({err})"); continue
        base, n_ = head.get("baseRefName") or "?", pr_label(pr)
        n = lambda *b: sum(1 for c in checks if c.get("bucket") in b)
        slug = (PR_SLUG.search(head.get("url") or "") or [None, None])[1]
        print(f"PR {n_} {head.get('url') or ''}: {head.get('state')}  base {base}  green {n('pass', 'skipping')}  pending {n('pending')}  red {n('fail', 'cancel')}"
              + (("  none configured" if head.get("state") == "OPEN" else f"  {head.get('state', '').lower()}") if not checks else "")
              + (f"  ignored red checks: {', '.join(ignored)}" if ignored else ""))
        for c in checks:
            if c.get("bucket") not in ("fail", "cancel"):
                continue
            res, why = base_result(cwd, slug, base, c.get("name")) if base != "?" else ("unknown", "the PR's base branch is unknown")
            kind = {"fail": "PRE-EXISTING", "pass": "NEW"}.get(res, "UNKNOWN")
            counts[{"fail": "pre", "pass": "new"}.get(res, "unknown")] += 1
            print(f"RED {n_} {c.get('name')}: {kind} ({why})")
    if pending:
        print(f"TIMEOUT: pending {'; '.join(pending)}")
    else:
        print(f"SETTLED: {len(rows)} PRs, none pending; red: {counts['new']} new, {counts['pre']} pre-existing, {counts['unknown']} unknown")
    return 0


def snapshot_one(cwd, pr):
    """One PR's state, mergeability, review decision and check buckets, or {"error": why}. Never waits, never writes."""
    try:
        head = json.loads(gh(cwd, "pr", "view", str(pr), "--json",
                             "state,isDraft,mergeStateStatus,mergeable,reviewDecision,baseRefName,headRefOid,url"))
        checks = pr_checks(cwd, pr) if head.get("state") == "OPEN" else []
        checks, _ = excuse_on_base(cwd, head, checks, {})
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        return {"error": str(e) or type(e).__name__}
    count = {b: sum(1 for c in checks if c.get("bucket") == b) for b in ("pass", "fail", "pending", "skipping")}
    count["fail"] += sum(1 for c in checks if c.get("bucket") == "cancel")
    return {"state": head.get("state"), "isDraft": bool(head.get("isDraft")), "mergeStateStatus": head.get("mergeStateStatus"),
            "mergeable": head.get("mergeable"), "reviewDecision": head.get("reviewDecision") or None, "baseRefName": head.get("baseRefName"),
            "headRefOid": head.get("headRefOid"), "checks": count,
            "red": [c.get("name") or "?" for c in checks if c.get("bucket") in ("fail", "cancel")], "error": None}


def snapshot(targets, workers=4):
    """{"at", "asked", "answered", "prs": {pr: entry}} for targets [(cwd, pr)]: one look each, a few at a time."""
    from concurrent.futures import ThreadPoolExecutor
    targets = list(dict.fromkeys((str(c) if c else None, str(p)) for c, p in targets))
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(targets) or 1))) as pool:
        got = list(pool.map(lambda t: snapshot_one(t[0], t[1]), targets))
    prs = {p: e for (_, p), e in zip(targets, got)}
    return {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "asked": len(prs),
            "answered": sum(1 for e in prs.values() if not e.get("error")), "prs": prs}


def snapshot_lines(snap):
    out = []
    for url, e in snap["prs"].items():
        if e.get("error"):
            out.append(f"UNVERIFIED {url}: {e['error']}")
            continue
        c = e["checks"]
        out.append(f"PR {url}: {e['state']}{' draft' if e['isDraft'] else ''}  merge {e.get('mergeStateStatus') or 'UNKNOWN'}"
                   f"{' conflicting' if e.get('mergeable') == 'CONFLICTING' else ''}  "
                   f"review {e.get('reviewDecision') or 'NONE'}  green {c['pass'] + c['skipping']}  pending {c['pending']}  red {c['fail']}")
    return out + [f"SNAPSHOT: asked {snap['asked']}  answered {snap['answered']}"]


def review_findings(data):
    """CRITICAL and HIGH findings from a review JSON: a list, or an object with a findings list."""
    items = data.get("findings", []) if isinstance(data, dict) else data
    return [f for f in items or [] if isinstance(f, dict) and str(f.get("severity", "")).upper() in BLOCKING]


def review_runs(cwd, head, checks, artifact, md):
    """Run ids that may hold the review artifact, most likely first, without repeats.

    The review check's link (its status target_url, the run URL) names the run that set the verdict, and only that
    run counts: an older run of the same PR holds findings on a superseded commit. Without a link: the runs on the
    head, then the newest pull_request_target run titled as the PR (such a run is recorded on the base's head
    commit, so `run list --commit <PR head>` misses it)."""
    for c in checks:
        m = RUN_LINK.search(c.get("link") or "") if artifact in (c.get("name") or "") else None
        if m:
            return [m.group(1)]
    ids = []
    for what, args in (("on the head", ["--commit", head.get("headRefOid") or ""]),
                       ("from pull_request_target", ["--event", "pull_request_target"])):
        try:
            runs = json.loads(gh(cwd, "run", "list", *args, "--limit", "30", "--json", "databaseId,displayTitle") or "[]")
        except RuntimeError as e:
            md.append(f"- runs {what} not listed: {e}")
            continue
        if "--event" in args:  # gh lists the newest first; older runs reviewed a superseded commit
            runs = [r for r in runs if (r.get("displayTitle") or None) == head.get("title")][:1]
        ids += [str(r["databaseId"]) for r in runs]
    return list(dict.fromkeys(ids))


STEP_END = "##[error]Process completed with exit code"  # the runner's last line for a step that failed
MARKS = ("❌", " [E]", "FAIL ", "##[error]")  # a failed flutter test (github, expanded reporters), a vitest file, the runner


def gh_twice(cwd, *args):
    """gh, tried once more when it fails: one network blip is no reason to call a check NO-EVIDENCE, or a job
    cancelled with no failed step of its own (#202)."""
    try:
        return gh(cwd, *args)
    except RuntimeError:
        return gh(cwd, *args)


def failed_step_log(cwd, job):
    """A job that cancels its own run on a failure ends `cancelled`, and `--log-failed` then prints nothing.
    Its steps still say which one failed, and when: return that step's lines of the job log (by their
    timestamps; `gh run view --log` names every step UNKNOWN STEP), failure lines first, and its name."""
    steps = json.loads(gh_twice(cwd, "api", f"repos/{{owner}}/{{repo}}/actions/jobs/{job}") or "{}").get("steps") or []
    bad = [s for s in steps if s.get("conclusion") == "failure"]
    if not bad:
        return "", None
    start, end = (bad[0].get("started_at") or "")[:19], (bad[0].get("completed_at") or "9999")[:19]
    text = []
    for row in gh_twice(cwd, "run", "view", "--job", job, "--log").splitlines():
        line = row.split("\t", 2)[-1].lstrip("\ufeff")
        if start <= line[:19] <= end:
            text.append(line.split(" ", 1)[1] if " " in line else "")
    # The times are whole seconds, so a neighbouring step can share an edge second: split at each step's
    # `##[group]Run` header and keep the failed step's own span: from the header that names it up to the header of
    # another step of the job (a composite action's inner steps print their own `##[group]Run` headers inside it).
    # When no header names it, or its span holds no failure line, the part that holds the failure: test failure
    # lines first, then the runner's `##[error]` (an out-of-memory kill prints no test failure, only its exit code),
    # else the longest. A passing lint step that ends in the same second prints many lines and must not stand in
    # for the step that failed (issue 197).
    def header(p):
        return p[0][len("##[group]"):].strip() if p and p[0].startswith("##[group]Run ") else None
    parts, cur = [], []
    for t in text:
        if t.startswith("##[group]Run ") and cur:
            parts.append(cur); cur = []
        cur.append(t)
    parts.append(cur)
    name = (bad[0].get("name") or "").strip()
    others = {(s.get("name") or "").strip() for s in steps if s is not bad[0]} - {name, ""}
    own, inside = [], False
    for p in parts:
        if name and header(p) == name and not inside:
            inside = True
        elif inside and header(p) in others:
            break
        if inside:
            end = next((i for i, t in enumerate(p) if t.startswith(STEP_END)), None)
            own += p if end is None else p[:end + 1]
            if end is not None:  # the step's own exit line ends it: a `run:` step after it shows its command, not its name
                break
    if not any(any(m in t for m in MARKS) for t in own):
        own = max(parts, key=lambda p: (sum(any(m in t for m in MARKS[:3]) for t in p),
                                        sum(MARKS[3] in t for t in p), len(p)))
    text = own
    marked = [t for t in text if any(m in t for m in MARKS) and not t.startswith("\x1b[36;1m")][:20]  # not the echoed script
    return "\n".join(marked + (["..."] if marked else []) + text), bad[0].get("name")


def feedback_md(fb, lines):
    """The round file's section on what the reviewers said since the cutoff."""
    md = [f"## PR reviews and comments since {fb['cutoff']}"]
    if fb["changes"]:
        md.append(f"- Changes requested by: {', '.join(fb['changes'])}")
    if fb["stale"]:
        md.append(f"- Still requesting changes from before the cutoff: {', '.join(fb['stale'])}")
    if fb["reviewers"]:
        md.append(f"- Reviewers: {reviewers_text(fb['reviewers'])}")
    for i in fb["items"]:
        md.append(f"### {i['kind']} by {i['author']} at {i['when']} {i['where']}".rstrip())
        body = i["body"].strip().splitlines()
        md += ["```", *body[-lines:], "```"] if body else ["- (empty)"]
    if not (fb["changes"] or fb["stale"] or fb["items"]):
        md.append("- NIL")
    return md


def collect(cwd, pr, out, lines, artifact, ack=None, rules_file=None):
    rules, head = read_rules(rules_file), pr_view(cwd, pr)
    checks, ignored_red = skip_ignored(pr_checks(cwd, pr), rules["ignored_checks"])
    failed = [c for c in checks if c.get("bucket") in ("fail", "cancel")]
    md = [f"# CI evidence: PR {head.get('url')}", f"Head: {head.get('headRefOid')}", ""]
    if ignored_red:
        md += [f"Red and ignored here (pr.ignored_checks): {', '.join(ignored_red)}", ""]
    no_evidence, cancelled = [], []
    for c in failed:
        md.append(f"## Check {c['name']} ({c.get('state')}) {c.get('link') or ''}".rstrip())
        m = RUN_LINK.search(c.get("link") or "")
        log, unread = "", False
        if m:
            try:
                args = ["--job", m.group(2)] if m.group(2) else [m.group(1)]
                log = gh_twice(cwd, "run", "view", *args, "--log-failed")
                if not log.strip() and m.group(2):
                    log, step = failed_step_log(cwd, m.group(2))
                    if step:
                        md.append(f"- failed step: {step} (this job failed on its own, then cancelled its own run, so it shows as cancelled)")
            except (RuntimeError, ValueError) as e:  # a job log never read says nothing of how the job ended
                log, unread = "", True
                md.append(f"- log not read: {e}")
        tail = log.strip().splitlines()
        if len(tail) > lines:  # the cut keeps the failure lines, wherever they are (a step that dumps a log after it)
            keep = [t for t in tail[:-lines] if any(m in t for m in MARKS) and not t.startswith("\x1b[36;1m")][:20]
            tail = keep + (["..."] if keep else []) + tail[-lines:]
        if tail:
            md += ["```", *tail, "```"]
        elif (c.get("bucket") == "cancel" and m and m.group(2) and not unread
              and not any("- failed step:" in x for x in md[-2:])):
            md.append("- cancelled with no failed step of its own: another job's failure or a newer push stopped it")
            cancelled.append(c["name"])
        else:
            no_evidence.append(c["name"])
        md.append("")
    blocking = []
    found = False
    for run_id in review_runs(cwd, head, checks, artifact, md):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                gh(cwd, "run", "download", run_id, "-n", artifact, "-D", tmp)
            except RuntimeError:
                continue  # this run has no such artifact
            found = True
            for f in sorted(Path(tmp).rglob("*.json")):
                try:
                    blocking += review_findings(json.loads(f.read_text(encoding="utf-8")))
                except ValueError:
                    md.append(f"- {f.name} in {artifact} is not JSON")
        if found:
            break
    md.append(f"## Review findings, CRITICAL and HIGH ({artifact})")
    if not found:
        md.append(f"- NIL: no run of this PR has an artifact named {artifact}")
    for f in blocking:
        where = f"{f.get('file') or '?'}:{f.get('line') or '?'}"
        md.append(f"- {str(f.get('severity')).upper()} {where} {f.get('title') or ''}: {f.get('detail') or f.get('message') or ''}"
                  f"{' Suggestion: ' + f['suggestion'] if f.get('suggestion') else ''}".rstrip())
    if found and not blocking:
        md.append("- NIL")
    if blocking:  # a failed review check whose findings are here has its evidence
        no_evidence = [n for n in no_evidence if artifact not in n]
    if len(cancelled) + len(no_evidence) == len(failed) and not blocking:  # nothing failed on its own: a runner died
        no_evidence, cancelled = no_evidence + cancelled, []
    md.append("")
    try:
        fb = pr_feedback(cwd, pr, head, ack, {**rules, "open_findings": "block"},
                         pushed_at(cwd, pr, head, checks) if rules["reviewers"] else "")
        md += feedback_md(fb, lines)
        review = f"  REVIEW: {', '.join(fb['changes']) or 'NIL'}  COMMENTS: {len(fb['items'])}  UNTIL: {fb['until'] or 'NIL'}"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        md += ["## PR reviews and comments", f"- not read: {e}"]
        review = "  REVIEW: UNKNOWN  COMMENTS: UNKNOWN  UNTIL: NIL"
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text("\n".join(md).rstrip() + "\n", encoding="utf-8")
    print(f"CI: {out}  FAILED: {len(failed)}  BLOCKING: {len(blocking)}  NO-EVIDENCE: {', '.join(no_evidence) or 'NIL'}"
          f"  CANCELLED: {len(cancelled)}{review}")
    return 0


def ack_until(path, until):
    t = utc(until)
    if not t:
        raise ValueError(f"--until {until!r} is not an ISO time")
    t = max(t, read_ack(path))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(t + "\n", encoding="utf-8")
    print(f"ACK: {t}")
    return 0


def reviews(rule, count, owners):
    """(approving reviews a rule counts, whether it asks for a code owner's)."""
    return int(rule.get(count) or 0), bool(rule.get(owners))


def approvals(cwd, base):
    need, src, unread, code_owners = 0, None, None, False
    try:
        for r in json.loads(gh(cwd, "api", f"repos/{{owner}}/{{repo}}/rules/branches/{base}") or "[]"):
            n, owned = reviews(r.get("parameters") or {}, "required_approving_review_count", "require_code_owner_review") \
                if r.get("type") == "pull_request" else (0, False)
            code_owners = code_owners or owned
            if n > need:
                need, src = n, "rules"
    except (RuntimeError, ValueError) as e:
        unread = e  # an older GHES, a 403, the network: the protection may still answer
    try:
        prot = json.loads(gh(cwd, "api", f"repos/{{owner}}/{{repo}}/branches/{base}/protection") or "{}")
        n, owned = reviews(prot.get("required_pull_request_reviews") or {}, "required_approving_review_count",
                           "require_code_owner_reviews")
        code_owners = code_owners or owned
        if n > need:
            need, src = n, "protection"
    except (RuntimeError, ValueError) as e:
        if "not protected" not in str(e).lower():  # 404 Branch not protected is an answer; 403 is not
            unread = unread or e
    if not need and unread:
        print(f"APPROVALS: UNKNOWN  WHY: {unread}"); return 0
    none = "APPROVALS: 0 CODE-OWNER: only for owned paths" if code_owners else "APPROVALS: 0"
    print(f"APPROVALS: {need}  FROM: {src}" if need else none)
    return 0


def required_command(cwd, base, need):
    """`REQUIRED: YES|NO|UNKNOWN <why>`: whether the rulesets or the classic protection of `base` require `need`."""
    repo, found, unread = "repos/{owner}/{repo}", False, None
    try:
        found = need in rule_contexts(repo, base, cwd)
    except UNREAD as e:
        unread = e
    try:
        prot = json.loads(gh(cwd, "api", f"{repo}/branches/{quote(base, safe='/')}/protection") or "{}")
        rule = prot.get("required_status_checks") or {}
        found = found or need in [*(rule.get("contexts") or []), *(c.get("context") for c in rule.get("checks") or [])]
    except UNREAD as e:
        if "not protected" not in str(e).lower():  # as in approvals
            unread = unread or e
    print("REQUIRED: YES" if found else f"REQUIRED: UNKNOWN {unread}" if unread else "REQUIRED: NO")
    return 0


def task_state(*args):
    """A tempo_state.py command: this script itself opens no store."""
    return subprocess.run([sys.executable, str(Path(__file__).resolve().with_name("tempo_state.py")), *map(str, args)], timeout=120,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)


def task_pr(folder, pr=None, over=False):
    """(url, checkout, files dir, how to run tempo_config.py) of the task's OPEN PR to work on: `pr` (a URL or number),
    else the only open one. over: one given with `pr` may have merged or closed since."""
    r = task_state("pr", folder, "watches", *(["all"] if over and pr else []))
    if r.returncode != 0:
        raise ValueError(((r.stderr or r.stdout).strip().splitlines() or [f"--task {folder} cannot be read"])[-1])
    got = json.loads(r.stdout)
    here = got["prs"]
    hit = [w for w in here if not pr or w["url"] == pr or ("/pull/" not in str(pr) and pr_label(w["url"]) == pr_label(pr))]
    if len(hit) != 1:
        raise ValueError(f"{Path(folder).name} has {'no open PR' if not here else f'{len(hit)} open PRs'}"
                         + (f" {pr}" if pr else "") + (": give one with --pr: " + ", ".join(w["url"] for w in here) if here else ""))
    return hit[0]["url"], hit[0]["checkout"], Path(hit[0]["files"]), got["config"]


def write_rules(config, checkout, path):
    """The settings of the PR's own repo, read again so a changed one counts. When they cannot be read, the last ones hold;
    with none, that is an error: a blocked PR must not read green because its reviewers were not known."""
    try:
        r = subprocess.run([*config, "ci-rules", "--repo", str(checkout), "--out", str(path)], timeout=120,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        why = "" if r.returncode == 0 else ((r.stderr or r.stdout).strip().splitlines() or [f"exit {r.returncode}"])[-1]
    except (OSError, subprocess.TimeoutExpired) as e:
        why = str(e)
    if why and not path.exists():
        raise ValueError(f"the settings of {checkout} could not be read: {why}")
    if why:
        print(f"WARN: the settings of {checkout} could not be read, the last ones hold: {why}")


def fill_from_task(a):
    """--task: what a watch, collect, reviewers, ack or base-red of a task's PR needs, each flag given by hand kept."""
    url, checkout, files, config = task_pr(a.task, a.pr, over=a.cmd == "reviewers")
    a.pr = url
    if a.cmd == "ack":
        a.file = a.file or str(files / "reviews-read.txt")
        return
    a.repo = a.repo or checkout
    if a.cmd == "base-red":
        return
    if not a.rules:
        a.rules = str(files / "rules.json")
        write_rules(config, a.repo, files / "rules.json")
    if a.cmd == "reviewers":
        return
    a.ack = a.ack or str(files / "reviews-read.txt")
    if a.cmd == "watch":
        a.known_red = a.known_red or str(files / "known-red.txt")
        a.clock = a.clock or str(files / "watch.json")


def record_green(folder, url):
    """The callback that keeps a GREEN verdict with the task's PR: `quiet` {at, head, notes, base_red}. The fleet and a
    campaign read from it which red checks are the base's."""
    def keep(head, notes, base_red):
        data = {"head": head.get("headRefOid"), "notes": notes, "base_red": list(dict.fromkeys(base_red))}
        r = task_state("pr", folder, "quiet", url, "--data", json.dumps(data, ensure_ascii=False))
        if r.returncode != 0:
            print(f"WARN: the verdict was not recorded: {((r.stderr or r.stdout).strip().splitlines() or ['?'])[-1]}")
    return keep


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_ci.py", description="TEMPO CI wait")
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("approvals")
    s.add_argument("--base", required=True)
    s.add_argument("--repo", default=".")
    s = sp.add_parser("required")
    s.add_argument("--base", required=True)
    s.add_argument("--need", required=True)
    s.add_argument("--repo", default=".")
    s = sp.add_parser("settle")
    s.add_argument("--pr", action="append", required=True)
    s.add_argument("--repo", action="append", default=[])
    s.add_argument("--poll", type=float, default=60)
    s.add_argument("--max", type=float, default=3600)
    s.add_argument("--grace", type=float, default=120)
    s.add_argument("--rules", action="append", default=[])
    s = sp.add_parser("snapshot")
    s.add_argument("--pr", action="append", required=True)
    s.add_argument("--repo", action="append", default=[])
    s.add_argument("--json", action="store_true")
    s = sp.add_parser("ack")
    s.add_argument("--file")
    s.add_argument("--task")
    s.add_argument("--pr")
    s.add_argument("--until", required=True)
    s = sp.add_parser("reviewers")
    s.add_argument("--task")
    s.add_argument("--pr")
    s.add_argument("--repo")
    s.add_argument("--rules", default=None)
    s = sp.add_parser("base-red")
    s.add_argument("--task")
    s.add_argument("--pr")
    s.add_argument("--repo")
    s.add_argument("--list", action="store_true")
    s.add_argument("--check")
    s.add_argument("--why")
    s.add_argument("--failure", action="append", default=[])
    for name in ("watch", "collect"):
        s = sp.add_parser(name)
        s.add_argument("--task")
        s.add_argument("--pr")
        s.add_argument("--repo")
        s.add_argument("--ack", default=None)
        s.add_argument("--rules", default=None)
        if name == "watch":
            s.add_argument("--poll", type=float, default=60)
            s.add_argument("--max", type=float, default=None)
            s.add_argument("--settle", type=float, default=SETTLE_S)
            s.add_argument("--stuck", type=float, default=STUCK_S)
            s.add_argument("--require", action="append", default=[])
            s.add_argument("--known-red", default=None)
            s.add_argument("--clock", default=None)
        else:
            s.add_argument("--out", required=True)
            s.add_argument("--lines", type=int, default=80)
            s.add_argument("--artifact", default="ai-review")
    a = p.parse_args(argv)
    try:
        if a.cmd in ("watch", "collect", "reviewers", "ack", "base-red") and a.task:
            fill_from_task(a)
        if a.cmd == "base-red":
            a.repo = a.repo or "."
            if a.list:
                return base_red_list(a.repo)
            if not (a.pr and a.check and a.why):
                raise ValueError("base-red needs --task or --pr, --check and --why (or --list)")
        if a.cmd == "ack" and not a.file:
            raise ValueError("ack needs --task or --file")
        if a.cmd in ("watch", "collect", "reviewers"):
            a.repo = "." if a.repo is None else a.repo
            if not a.pr:
                raise ValueError(f"{a.cmd} needs --task or --pr")
            if not a.repo or not Path(a.repo).is_dir():
                raise ValueError(f"--repo {a.repo} is not a folder; give the checkout's path")
            if not PR_ARG.fullmatch(a.pr):
                raise ValueError(f"--pr {a.pr} is not a number, #number or a pull request URL")
        if a.cmd == "approvals":
            return approvals(a.repo, a.base)
        if a.cmd == "required":
            return required_command(a.repo, a.base, a.need)
        if a.cmd == "snapshot":
            repos = a.repo or [None]
            if len(repos) not in (1, len(a.pr)):
                raise ValueError("snapshot: give one --repo, or one per --pr")
            snap = snapshot(list(zip(repos * len(a.pr) if len(repos) == 1 else repos, a.pr)))
            print(json.dumps(snap, ensure_ascii=False) if a.json else "\n".join(snapshot_lines(snap)))
            return 0
        if a.cmd == "settle":
            repos = a.repo or ["."]
            if len(repos) not in (1, len(a.pr)):
                raise ValueError("settle: give one --repo, or one per --pr")
            if len(a.rules) not in (0, len(a.pr)):
                raise ValueError("settle: give no --rules, or one per --pr")
            return settle(list(zip(repos * len(a.pr) if len(repos) == 1 else repos, a.pr)), a.poll, a.max, a.grace, a.rules)
        if a.cmd == "ack":
            return ack_until(a.file, a.until)
        if a.cmd == "watch":
            return watch(a.repo, a.pr, a.poll, a.max, a.require, a.ack, a.known_red, a.rules, a.settle, a.stuck, a.clock,
                         record_green(a.task, a.pr) if a.task else None)
        if a.cmd == "base-red":
            return base_red_command(a.repo, a.pr, a.check, a.why, a.failure)
        if a.cmd == "reviewers":
            return reviewers(a.repo, a.pr, a.rules)
        return collect(a.repo, a.pr, a.out, a.lines, a.artifact, a.ack, a.rules)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        print(f"ERROR: {e}"); return 1


if __name__ == "__main__":
    sys.exit(main())
