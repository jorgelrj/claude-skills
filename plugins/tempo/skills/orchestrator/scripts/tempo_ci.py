#!/usr/bin/env python3
"""TEMPO CI wait: watch an open PR's checks until it merges, and collect what a red check says.

Used by the CI-WAIT stage (orchestrator 3.12.1), which runs after SHIP when `limits.ci_rounds` is above 0.
TEMPO never merges: the repo's CI (or Jorge) does. This script only reads the PR with `gh`.

Usage: tempo_ci.py <command> --pr N [--repo DIR]   (approvals and required take --base, ack --file and --until, instead)
watch, collect and reviewers take --pr N, #N or a pull request URL and a --repo that is a folder; anything else is an
`ERROR:` line and exit 1 before any gh call.
  watch   --pr N [--poll S] [--max S] [--green-max S] [--require NAME]... [--ack FILE] [--known-red FILE]
          [--rules FILE] [--ready [--merged-by auto|person] [--merge-wait MIN]]
                                        poll `gh pr view` and `gh pr checks` every --poll seconds (default 60)
                                        for at most --max seconds (default 3600), then print one verdict line and exit 0:
                                          MERGED: <url>            the PR merged; the task may end
                                          CLOSED: <url>            closed without a merge
                                          CONFLICT: <url>          the PR conflicts with its base (CI does not run): merge state DIRTY
                                                                   or mergeable CONFLICTING
                                          BEHIND: <url>            every check passed and the PR is behind its base: run an UPDATE
                                                                   (a pending or red check wins: RED comes first)
                                          DRAFT: <url>             a draft never merges: `gh pr ready`
                                          RED: <check>, ...        a check failed or was cancelled (and not excused, below),
                                                                   and none is pending
                                          REVIEW: CHANGES_REQUESTED by <login>, ...[; <n> new comments since <time> (<login> <n>, ...)]
                                                                   a review submitted since the cutoff requests changes
                                          COMMENTS: <n> new since <time> (<login> <n>, ...)
                                                                   new review bodies, inline review comments or PR comments
                                          TIMEOUT: green|pending <checks>   nothing decided within --max
                                          TIMEOUT: changes-requested by <login>, ... (before <time>); <green text>
                                                                   an acked changes request still stands: the PR waits on the
                                                                   reviewer's re-review (or a dismissal), not on a merge
                                          ERROR: <gh error>        every poll of the window failed, two or more
                                                                   (auth, repo, network); one failed poll is a blip
                                          ERROR: <gh error>        also, before --max, after 3 polls in a row that failed with a
                                                                   cause no retry heals: not a git repository, Could not
                                                                   resolve to a ..., HTTP 401 or HTTP 404 (checks, PR or
                                                                   review read). Any other outcome starts the count over
                                        A cancelled check is excused (read as skipped) when another entry of the same name was
                                        not cancelled, or when required names are known and it is not one: the --require
                                        names plus the required_status_checks of the base's rulesets
                                        (`gh api .../rules/branches/<base>`, read only when a check is cancelled). A green
                                        line then ends `; cancelled, not required: <check>, ...`, and a rules-required check
                                        that has not reported counts as pending. No name known: cancelled is red.
                                        --green-max S ends the watch `TIMEOUT: green ...` once the PR has only waited on a
                                        merge for S seconds without a break (default 0 = off, the window is --max): every
                                        check passed, no conflict, not BEHIND or BLOCKED, no standing changes request, reviewDecision
                                        APPROVED or empty (never REVIEW_REQUIRED), nothing new since the cutoff. A pending
                                        or red check, a blocker or an unread poll restarts the window. A repo whose
                                        auto-merge takes longer than S seconds is read as waiting on a merge (6.8.1).
                                        --require names a check that must report before a verdict: until it
                                        appears it counts as pending (a commit status such as ai-review shows
                                        up only when its run ends). A value may hold several names split by
                                        commas or spaces: `--require ci-gate,ai-review` is two checks.
                                        When the window ends with every reported check finished and a required
                                        name never seen, a `WARN: ... never reported` line comes before the
                                        TIMEOUT line (a misspelled name waits out --max); the verdict is the last line.
                                        Reviews and comments: once no check is pending (and on the window's last
                                        poll, and at MERGED or CLOSED) it also reads the PR's reviews
                                        (`gh api .../pulls/N/reviews`), inline review comments (`.../pulls/N/comments`)
                                        and PR comments (`.../issues/N/comments`), all of the repository and server in the
                                        PR's own URL. New means after the cutoff: the
                                        time in --ack FILE (what TEMPO already read and handled, written by `ack`);
                                        no FILE yet, everything counts. A new commit never moves it: a comment that
                                        came during a CI round is new until acked. A changes request submitted before
                                        the cutoff (so acked) that still stands is not new: the verdict is
                                        `TIMEOUT: changes-requested by <login> (before <time>); <green text>`. TEMPO's own comments do
                                        not count: a body holding `<!-- qa-evidence ` (the QA comment, 3.12.2) or
                                        `<!-- agent-reply -->` (every other comment TEMPO posts), or a one-line slash
                                        command such as `/code-review`. RED wins over REVIEW and COMMENTS (the CI round's
                                        `collect` reads them too); REVIEW and COMMENTS win over TIMEOUT. At MERGED or
                                        CLOSED, a `REVIEW-OPEN: <what is open>` line comes before the verdict when a
                                        changes request still stands or comments since the cutoff were never read, and
                                        `WARN: reviews not read: <gh error>` when they could not be read.
                                        --known-red FILE lists checks (one name per line) that fail on the base too:
                                        such a check failing here makes no RED, and a green TIMEOUT state ends
                                        `; red on the base too: <check>, ...`. A missing FILE lists none.
                                        --rules FILE is what `tempo_config.py ci-rules --out FILE` wrote: this repo's
                                        pr.ignored_checks, pr.reviewers, pr.reviewer_wait_minutes and pr.open_findings
                                        (a missing FILE sets none; one that cannot be read is an ERROR).
                                        An ignored check is never waited on and never red; one that failed is named in
                                        the green line (`; ignored red checks: <check>, ...`).
                                        A configured reviewer's verdict is their latest review or PR comment that holds
                                        one: the review state APPROVED or CHANGES_REQUESTED, else the configured text in
                                        the body (`blocked` read first, then `suggestions`, then `approved`). A blocked
                                        verdict counts as a changes request (REVIEW, and once acked
                                        `TIMEOUT: changes-requested`). A comment holding `sha=<40 hex>` is an answer to the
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
                                        from the last check's end when that is later
                                        (`TIMEOUT: pending review by <login>`), other comments held meanwhile so one
                                        round reads them all; past it the watch goes on and the line says
                                        `<login> has not answered since the last push`. Every green line ends
                                        `; reviewers: <login> <verdict>, ...`, and MERGED or CLOSED gets a `REVIEWERS:`
                                        line before it. open_findings `list`: the comments of a configured reviewer whose
                                        verdict is not blocked are named in the green line, not a COMMENTS verdict.
                                        --ready also ends the watch once the PR only waits for its merge or an approval,
                                        or cannot get there; the lines above stay as they are:
                                          READY: needs-merge <url>; <why>     nothing holds the merge; why is `<login>
                                                                              approved with suggestions`, `merged by a person`
                                                                              or `nothing merged it in <MIN> min`
                                          READY: needs-approval <url>         GitHub blocks the merge: reviewDecision
                                                                              REVIEW_REQUIRED, or merge state BLOCKED on two
                                                                              polls in a row
                                          BLOCKED: <url>; <why>               a configured reviewer did not answer within
                                                                              reviewer_wait_minutes, or every red check fails
                                                                              on the base too (--known-red, or read from the
                                                                              base branch) and one of them is required
                                        Ready: every check passed or skipped, and every configured reviewer answered the
                                        last push without a blocked verdict. A required check (--require and the base's
                                        rulesets, ignored ones left out) that has not reported holds READY back
                                        (`TIMEOUT: pending <name>`). A poll with unread reviews, a gh failure or an
                                        UNKNOWN merge state says neither line. --merged-by person says READY at once;
                                        --merged-by auto (the default) first gives the repo's automation --merge-wait
                                        minutes (default 10) to merge it, counted over ready polls without a break,
                                        except for a suggestions verdict nothing blocks. --green-max is ignored.
                                        The orchestrator runs it as a background Bash command; the spawn guard
                                        allows it by name (the whole command only). --max 100 runs it in the
                                        foreground under the 110 s cap instead.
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
  ack --file FILE --until TIME          record that the reviews and comments up to TIME (collect's UNTIL) are handled:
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
                                        TEMPO's reviewers never approve on GitHub, so n above 0 means the PR waits on Jorge.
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
import json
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


def pr_view(cwd, pr, timeout=120, reviews=False, auto_merge=False):
    """`gh pr view` as JSON. reviews=True also asks for the PR's `reviews` (the fleet's PR look reads them when
    reviewDecision is empty); the watch never does, so its payload stays small. auto_merge=True also asks for
    `autoMergeRequest` (watch --ready)."""
    fields = "state,isDraft,mergeStateStatus,mergeable,headRefOid,url,title,reviewDecision,baseRefName" + (",reviews" if reviews else "") + (",autoMergeRequest" if auto_merge else "")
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


def base_contexts(cwd, head, cache):
    """The check names the rulesets of the PR's base require, [] when they cannot be read. A read that succeeds is kept in
    `cache` per base."""
    base = head.get("baseRefName")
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
    """(KIND, text) once the PR's fate is decided or needs TEMPO, else None (keep waiting)."""
    url = pr.get("url") or ""
    if pr.get("state") == "MERGED":
        return "MERGED", url
    if pr.get("state") == "CLOSED":
        return "CLOSED", url
    if pr.get("mergeStateStatus") == "DIRTY" or pr.get("mergeable") == "CONFLICTING":  # GitHub runs no pull_request workflow on a conflicting PR
        return "CONFLICT", url
    if pr.get("isDraft"):
        return "DRAFT", url
    red = [c["name"] for c in checks if c.get("bucket") in ("fail", "cancel")]
    if red and not any(c.get("bucket") == "pending" for c in checks):  # one round reads every check's verdict
        return "RED", ", ".join(red)
    if pr.get("mergeStateStatus") == "BEHIND" and checks and not any(c.get("bucket") == "pending" for c in checks) and not red:
        return "BEHIND", url  # every check passed and the base moved on: an UPDATE, nothing to resolve
    return None


def waiting(checks):
    pending = [c["name"] for c in checks if c.get("bucket") == "pending"]
    red = [c["name"] for c in checks if c.get("bucket") in ("fail", "cancel")]
    if pending or not checks:
        return "pending " + (", ".join(pending) or "(no checks reported yet)") + (f"; red so far: {', '.join(red)}" if red else "")
    return "green (every check passed; the PR is not merged yet)"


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


RULES = {"ignored_checks": [], "reviewers": [], "reviewer_wait_minutes": 30, "open_findings": "block"}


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


def merge_ready(head, state):
    """Whether this poll's PR only waits on a merge: green checks (no standing changes request: that state starts
    `changes-requested`), nothing conflicting, BEHIND its base or BLOCKED by a rule the review decision does not show, and reviewDecision APPROVED or empty (a repo that
    requires no review). `REVIEW_REQUIRED` and `CHANGES_REQUESTED` wait on a person, not on a merge."""
    return (state.startswith("green") and head.get("mergeStateStatus") not in ("BEHIND", "BLOCKED")
            and head.get("mergeable") != "CONFLICTING" and (head.get("reviewDecision") or "APPROVED") == "APPROVED")


def outcome(head, checks, states, merged_by, held, merge_wait, blocked_polls, base_red, reviewer_overdue, reviewer_wait):
    """What `watch --ready` says of a PR no other line speaks for: ("READY", text), ("BLOCKED", text), ("MERGING", "")
    while the repo's automation may still merge it, or None (nothing to say yet). Pure: `states` is reviewer_states,
    `held` how long the PR has been ready and `merge_wait` and `reviewer_wait` are minutes, `blocked_polls` the BLOCKED
    polls in a row and `base_red` the required checks that fail on the base."""
    url, status = head.get("url") or "", head.get("mergeStateStatus")
    if "UNKNOWN" in (status, head.get("mergeable")):  # GitHub is still working it out: a conflict or BEHIND may follow
        return None
    if base_red:
        return "BLOCKED", f"{url}; required checks fail on the base too: {', '.join(base_red)}"
    if not checks or any(c.get("bucket") not in ("pass", "skipping") for c in checks) \
            or any(s["current"] and s["verdict"] == "blocked" for s in states):
        return None
    late = [s["login"] for s in states if not s["current"]]
    if late:
        if not reviewer_overdue:
            return None
        return "BLOCKED", f"{url}; {', '.join(late)} has not answered since the last push (waited {reviewer_wait:g} min)"
    auto, inside = merged_by == "auto", held < merge_wait
    suggested = [s["login"] for s in states if s["verdict"] == "suggestions"]
    required = head.get("reviewDecision") == "REVIEW_REQUIRED"
    blocked = required or status == "BLOCKED"
    if status == "BLOCKED" and not required and blocked_polls < 2:  # one poll may only be GitHub catching up
        return ("MERGING", "") if auto and not suggested and inside else None
    if auto and inside:
        if not suggested and (not blocked or head.get("autoMergeRequest")):
            return "MERGING", ""
        if blocked:
            return None
    if blocked:
        return "READY", f"needs-approval {url}"
    if suggested:
        why = f"{', '.join(suggested)} {VERDICT_TEXT['suggestions']}"
    else:
        why = "merged by a person" if merged_by == "person" else f"nothing merged it in {merge_wait:g} min"
    return "READY", f"needs-merge {url}; {why}"


def red_on_base(cwd, head, checks, hits, required):
    """(checks, names): when no check is pending and every red one fails on the PR's base too, with one of them or of
    the known-red `hits` required, the red ones read as passed, and their names."""
    red = [c.get("name") for c in checks if c.get("bucket") in ("fail", "cancel")]
    if not red or any(c.get("bucket") == "pending" for c in checks) or not set(required) & {*red, *hits}:
        return checks, []
    slug, base = (PR_SLUG.search(head.get("url") or "") or [None, None])[1], head.get("baseRefName")
    if not base or any(base_result(cwd, slug, base, name)[0] != "fail" for name in dict.fromkeys(red)):
        return checks, []
    return known_red_pass(checks, red)


def watch(cwd, pr, poll, max_s, require=(), ack=None, known_red=None, green_max=0, rules_file=None, ready=False,
          merged_by="auto", merge_wait=10):
    rules, pushes, started = read_rules(rules_file), {}, utc(datetime.now(timezone.utc).isoformat())
    end, answered, fails, reported = time.time() + max_s, False, 0, None
    green_since = None  # when the PR began only to wait on a merge (--green-max)
    stuck, contexts = 0, {}  # polls in a row with a permanent failure; the required checks of each base read
    require, known = required_names(require), read_names(known_red)
    ready_since, blocked_polls = None, 0  # --ready: since when the PR is ready, and its BLOCKED polls in a row
    while True:
        last = time.time() + poll > end
        read = False  # this poll's answer came whole
        failure = None  # what this poll could not read
        unreported, required_red, states, hits = [], [], [], []  # --ready only
        try:
            reported = pr_checks(cwd, pr)
            checks, ignored_red = skip_ignored(with_required(reported, require), rules["ignored_checks"])
            unpassed = checks  # as reported, for --ready
            checks, base_red = known_red_pass(checks, known)
            head = pr_view(cwd, pr, auto_merge=ready)
            checks, not_required = excuse_on_base(cwd, head, checks, contexts, require, rules["ignored_checks"])
            if ready:
                required = [n for n in dict.fromkeys([*require, *base_contexts(cwd, head, contexts)])
                            if n not in rules["ignored_checks"]]
                unreported = [n for n in required if n not in {c.get("name") for c in checks}]
                # a superseded cancelled entry is not red, listed in --known-red or not (base_red only words the line)
                known_hits = known_red_pass(excuse_cancelled(unpassed, ())[0], known)[1]
                checks, hits = red_on_base(cwd, head, checks, known_hits, required)
                base_red += hits
                required_red = [n for n in dict.fromkeys(known_hits + hits) if n in required]
            v = verdict(head, checks)
            if hits and v and v[0] == "BEHIND":
                v = None  # without --ready this reads RED, and only BLOCKED replaces a RED
            state, answered = waiting(checks), True
            if base_red and state.startswith("green"):
                state += f"; red on the base too: {', '.join(base_red)}"
            if ignored_red and state.startswith("green"):
                state += f"; ignored red checks: {', '.join(ignored_red)}"
            if not_required and state.startswith("green"):
                state += f"; cancelled, not required: {', '.join(not_required)}"
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
            v, state = None, f"pending (gh did not answer: {e})"  # a network blip is not a verdict
            err, fails, failure = e, fails + 1, e
        else:
            read = True
            ended = v and v[0] in ("MERGED", "CLOSED")
            settled = checks and not any(c.get("bucket") == "pending" for c in checks)
            if ended or (not v and (settled or last)):  # what the reviewers said, once the checks have had theirs
                try:
                    sha = head.get("headRefOid")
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
                        if not v and fb["stale"] and state.startswith("green"):
                            state = f"changes-requested by {', '.join(fb['stale'])} (before {fb['cutoff']}); {state}"
                        states = fb["reviewers"]
                        late = [s["login"] for s in states if not s["current"]]
                        if late and settled and waited(max([pushes.get(sha) or started] + check_times(checks, "completedAt"))) < rules["reviewer_wait_minutes"]:
                            # a slow reviewer: hold what the others said, so one round reads everything
                            state = f"pending review by {', '.join(late)}"
                            v = v if last and v and v[0] == "REVIEW" else None
                        elif fb["reviewers"] and settled:
                            state += f"; reviewers: {reviewers_text(fb['reviewers'])}"
                        if fb["listed"] and not state.startswith("pending"):
                            state += f"; open findings, listed only: {len(fb['listed'])} ({by_author(fb['listed'])})"
        if ready and read and v is None and unreported and not required_red and state.startswith("green"):
            state = f"pending {', '.join(unreported)}"  # holds READY only: it is not one of the checks
        # a green state means this poll read the reviews and no review line or pending reviewer stands
        if ready and read and v is None and state.startswith("green"):
            late = any(not s["current"] for s in states)
            if late:
                ready_since, blocked_polls = None, 0
            else:
                ready_since = time.time() if ready_since is None else ready_since
                blocked_now = head.get("mergeStateStatus") == "BLOCKED" and head.get("mergeable") != "UNKNOWN"
                blocked_polls = blocked_polls + 1 if blocked_now else 0
            held = 0 if ready_since is None else (time.time() - ready_since) / 60
            said = outcome(head, checks, states, merged_by, held, merge_wait, blocked_polls, required_red, late,
                           rules["reviewer_wait_minutes"])
            v = said if said and said[0] != "MERGING" else None
        else:
            ready_since, blocked_polls = None, 0
        if v:
            print(f"{v[0]}: {v[1]}"); return 0
        stuck = stuck + 1 if failure and any(c in str(failure) for c in PERMANENT) else 0
        if stuck >= 3:
            print(f"ERROR: {failure}"); return 0
        if green_max and not ready and v is None and read and merge_ready(head, state):
            green_since = green_since or time.time()
            if time.time() - green_since >= green_max:
                print(f"TIMEOUT: {state}"); return 0
        else:
            green_since = None  # a pending or red check, a blocker or an unanswered poll restarts the window
        if last:
            missing = missing_required(reported or [], require)
            if missing:  # a hint only: the verdict still counts the name as pending
                print(f"WARN: every other check has finished but {', '.join(missing)} never reported; is the name right? "
                      f"reported: {', '.join(c.get('name') or '?' for c in reported)}")
            print(f"ERROR: gh did not answer in the window: {err}" if not answered and fails > 1 else f"TIMEOUT: {state}")
            return 0
        time.sleep(poll)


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
    """How `check` ended on the head of the base branch of the repo `slug` (owner/name, from the PR's own URL, never from the
    folder gh runs in): ('fail'|'pass', why), or ('unknown', why) when the answer is not final or cannot be read: the base's
    run is still going, it has no check of that name (a workflow that runs only on pull requests, so nothing says the PR's
    red check is not new), or the lookup failed."""
    if not slug:
        return "unknown", "the PR's repository is unknown"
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
                return "unknown", f"still running on {base}"
            if any(r.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required", "startup_failure") for r in hit):
                return "fail", f"fails on {base}"
            return "pass", f"passes on {base}"
        st = json.loads(gh(cwd, "api", f"repos/{slug}/commits/{base}/status") or "{}")
        hit = [s for s in st.get("statuses", []) if s.get("context") == check]
        if hit:
            state = hit[0].get("state")
            if state in ("failure", "error"):
                return "fail", f"fails on {base}"
            return ("pass", f"passes on {base}") if state == "success" else ("unknown", f"still {state} on {base}")
        return "unknown", f"{base} has no check named {check}, so it cannot be compared"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        return "unknown", f"could not read {base}: {e}"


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
    s.add_argument("--file", required=True)
    s.add_argument("--until", required=True)
    s = sp.add_parser("reviewers")
    s.add_argument("--pr", required=True)
    s.add_argument("--repo", default=".")
    s.add_argument("--rules", default=None)
    for name in ("watch", "collect"):
        s = sp.add_parser(name)
        s.add_argument("--pr", required=True)
        s.add_argument("--repo", default=".")
        s.add_argument("--ack", default=None)
        s.add_argument("--rules", default=None)
        if name == "watch":
            s.add_argument("--poll", type=float, default=60)
            s.add_argument("--max", type=float, default=3600)
            s.add_argument("--require", action="append", default=[])
            s.add_argument("--known-red", default=None)
            s.add_argument("--green-max", type=float, default=0)
            s.add_argument("--ready", action="store_true")
            s.add_argument("--merged-by", choices=("auto", "person"), default="auto")
            s.add_argument("--merge-wait", type=float, default=10)
        else:
            s.add_argument("--out", required=True)
            s.add_argument("--lines", type=int, default=80)
            s.add_argument("--artifact", default="ai-review")
    a = p.parse_args(argv)
    try:
        if a.cmd in ("watch", "collect", "reviewers"):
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
            return watch(a.repo, a.pr, a.poll, a.max, a.require, a.ack, a.known_red, a.green_max, a.rules,
                         a.ready, a.merged_by, a.merge_wait)
        if a.cmd == "reviewers":
            return reviewers(a.repo, a.pr, a.rules)
        return collect(a.repo, a.pr, a.out, a.lines, a.artifact, a.ack, a.rules)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        print(f"ERROR: {e}"); return 1


if __name__ == "__main__":
    sys.exit(main())
