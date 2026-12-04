#!/usr/bin/env python3
"""TEMPO CI wait: watch an open PR's checks until it merges, and collect what a red check says.

Used by the CI-WAIT stage (orchestrator 3.12.1), which runs after SHIP when `limits.ci_rounds` is above 0.
TEMPO never merges: the repo's CI (or Jorge) does. This script only reads the PR with `gh`.

Usage: tempo_ci.py <command> --pr N [--repo DIR]   (approvals takes --base instead of --pr)
  watch   --pr N [--poll S] [--max S] [--require NAME]...
                                        poll `gh pr view` and `gh pr checks` every --poll seconds (default 60)
                                        for at most --max seconds (default 3600), then print one verdict line and exit 0:
                                          MERGED: <url>            the PR merged; the task may end
                                          CLOSED: <url>            closed without a merge
                                          CONFLICT: <url>          the PR conflicts with its base (CI does not run)
                                          DRAFT: <url>             a draft never merges: `gh pr ready`
                                          RED: <check>, ...        a check failed or was cancelled, and none is pending
                                          TIMEOUT: green|pending <checks>   nothing decided within --max
                                          ERROR: <gh error>        every poll of the window failed, two or more
                                                                   (auth, repo, network); one failed poll is a blip
                                        --require names a check that must report before a verdict: until it
                                        appears it counts as pending (a commit status such as ai-review shows
                                        up only when its run ends). A value may hold several names split by
                                        commas or spaces: `--require ci-gate,ai-review` is two checks.
                                        When the window ends with every reported check finished and a required
                                        name never seen, a `WARN: ... never reported` line comes before the
                                        TIMEOUT line (a misspelled name waits out --max); the verdict is the last line.
                                        The orchestrator runs it as a background Bash command; the spawn guard
                                        allows it by name (the whole command only). --max 100 runs it in the
                                        foreground under the 110 s cap instead.
  collect --pr N --out FILE [--lines N] [--artifact NAME]
                                        write the evidence of the red checks to FILE: the last --lines lines
                                        (default 80) of `gh run view --log-failed` per failed job, and the
                                        CRITICAL and HIGH findings of the review JSON in the artifact NAME
                                        (default ai-review) of the review's run: only the run in the review check's
                                        link when it has one; else runs on the PR head, then the newest
                                        pull_request_target run (recorded on the base, not the head) whose
                                        title is the PR's. Prints
                                        `CI: FILE  FAILED: <n>  BLOCKING: <n>  NO-EVIDENCE: <checks or NIL>  CANCELLED: <n>`.
                                        A job that cancelled its own run after a failed step (a fail-fast step)
                                        still gives that step's log, read through the job's steps. A job cancelled
                                        with no failed step of its own counts under CANCELLED, not NO-EVIDENCE,
                                        unless no check in the round failed on its own (a runner died).
  approvals --base BRANCH              how many approving reviews a PR into BRANCH needs, from the branch's rulesets
                                        (`gh api repos/{owner}/{repo}/rules/branches/BRANCH`, readable by anyone who
                                        can read the repo) and its classic protection (needs admin). Prints one line:
                                          APPROVALS: <n>  FROM: rules|protection   n reviews required (the highest)
                                          APPROVALS: 0                             none required
                                          APPROVALS: UNKNOWN  WHY: <gh error>      none found, and the rulesets or the
                                                                                   protection could not be read
                                        A required code-owner review counts as one.
                                        TEMPO's reviewers never approve on GitHub, so n above 0 means the PR waits on Jorge.
Exit 0 ok, 1 gh failed or usage error.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

BLOCKING = ("CRITICAL", "HIGH")
RUN_LINK = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")


def gh(cwd, *args, ok=(0,)):
    # gh writes UTF-8 whatever the console code page says; a stream it left empty can come back as None (Windows)
    r = subprocess.run(["gh", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, stdin=subprocess.DEVNULL)
    out, err = r.stdout or "", r.stderr or ""
    if r.returncode not in ok:
        lines = (err or out).strip().splitlines()
        raise RuntimeError(f"gh {args[0]} {args[1] if len(args) > 1 else ''}: {lines[-1] if lines else f'exit {r.returncode}'}")
    return out


def pr_view(cwd, pr):
    return json.loads(gh(cwd, "pr", "view", str(pr), "--json", "state,isDraft,mergeStateStatus,headRefOid,url,title"))


def pr_checks(cwd, pr):
    # exit 1: a check failed, 8: checks pending; both still print the JSON. No checks yet is an error with no JSON.
    try:
        out = gh(cwd, "pr", "checks", str(pr), "--json", "name,state,bucket,link,workflow", ok=(0, 1, 8))
    except RuntimeError as e:
        if "no checks" in str(e).lower():
            return []
        raise
    return json.loads(out or "[]")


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


def verdict(pr, checks):
    """(KIND, text) once the PR's fate is decided or needs TEMPO, else None (keep waiting)."""
    url = pr.get("url") or ""
    if pr.get("state") == "MERGED":
        return "MERGED", url
    if pr.get("state") == "CLOSED":
        return "CLOSED", url
    if pr.get("mergeStateStatus") == "DIRTY":  # GitHub runs no pull_request workflow on a conflicting PR
        return "CONFLICT", url
    if pr.get("isDraft"):
        return "DRAFT", url
    red = [c["name"] for c in checks if c.get("bucket") in ("fail", "cancel")]
    if red and not any(c.get("bucket") == "pending" for c in checks):  # one round reads every check's verdict
        return "RED", ", ".join(red)
    return None


def waiting(checks):
    pending = [c["name"] for c in checks if c.get("bucket") == "pending"]
    red = [c["name"] for c in checks if c.get("bucket") in ("fail", "cancel")]
    if pending or not checks:
        return "pending " + (", ".join(pending) or "(no checks reported yet)") + (f"; red so far: {', '.join(red)}" if red else "")
    return "green (every check passed; the PR is not merged yet)"


def watch(cwd, pr, poll, max_s, require=()):
    end, answered, fails, reported = time.time() + max_s, False, 0, None
    require = required_names(require)
    while True:
        try:
            reported = pr_checks(cwd, pr)
            checks = with_required(reported, require)
            v = verdict(pr_view(cwd, pr), checks)
            state, answered = waiting(checks), True
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
            v, state = None, f"pending (gh did not answer: {e})"  # a network blip is not a verdict
            err, fails = e, fails + 1
        if v:
            print(f"{v[0]}: {v[1]}"); return 0
        if time.time() + poll > end:
            missing = missing_required(reported or [], require)
            if missing:  # a hint only: the verdict still counts the name as pending
                print(f"WARN: every other check has finished but {', '.join(missing)} never reported; is the name right? "
                      f"reported: {', '.join(c.get('name') or '?' for c in reported)}")
            print(f"ERROR: gh did not answer in the window: {err}" if not answered and fails > 1 else f"TIMEOUT: {state}")
            return 0
        time.sleep(poll)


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


MARKS = ("❌", " [E]", "FAIL ", "##[error]")  # a failed flutter test (github, expanded reporters), a vitest file, the runner


def failed_step_log(cwd, job):
    """A job that cancels its own run on a failure ends `cancelled`, and `--log-failed` then prints nothing.
    Its steps still say which one failed, and when: return that step's lines of the job log (by their
    timestamps; `gh run view --log` names every step UNKNOWN STEP), failure lines first, and its name."""
    steps = json.loads(gh(cwd, "api", f"repos/{{owner}}/{{repo}}/actions/jobs/{job}") or "{}").get("steps") or []
    bad = [s for s in steps if s.get("conclusion") == "failure"]
    if not bad:
        return "", None
    start, end = (bad[0].get("started_at") or "")[:19], (bad[0].get("completed_at") or "9999")[:19]
    text = []
    for row in gh(cwd, "run", "view", "--job", job, "--log").splitlines():
        line = row.split("\t", 2)[-1].lstrip("\ufeff")
        if start <= line[:19] <= end:
            text.append(line.split(" ", 1)[1] if " " in line else "")
    # The times are whole seconds, so a neighbouring step can share an edge second: split at each step's
    # `##[group]Run` header and keep the part that holds the failure (else the longest).
    parts, cur = [], []
    for t in text:
        if t.startswith("##[group]Run ") and cur:
            parts.append(cur); cur = []
        cur.append(t)
    parts.append(cur)
    text = max(parts, key=lambda p: (sum(any(m in t for m in MARKS[:3]) for t in p), len(p)))
    marked = [t for t in text if any(m in t for m in MARKS) and not t.startswith("\x1b[36;1m")][:20]  # not the echoed script
    return "\n".join(marked + (["..."] if marked else []) + text), bad[0].get("name")


def collect(cwd, pr, out, lines, artifact):
    head = pr_view(cwd, pr)
    checks = pr_checks(cwd, pr)
    failed = [c for c in checks if c.get("bucket") in ("fail", "cancel")]
    md = [f"# CI evidence: PR {head.get('url')}", f"Head: {head.get('headRefOid')}", ""]
    no_evidence, cancelled = [], []
    for c in failed:
        md.append(f"## Check {c['name']} ({c.get('state')}) {c.get('link') or ''}".rstrip())
        m = RUN_LINK.search(c.get("link") or "")
        log = ""
        if m:
            try:
                args = ["--job", m.group(2)] if m.group(2) else [m.group(1)]
                log = gh(cwd, "run", "view", *args, "--log-failed")
                if not log.strip() and m.group(2):
                    log, step = failed_step_log(cwd, m.group(2))
                    if step:
                        md.append(f"- failed step: {step} (the job then cancelled its own run, so it shows as cancelled)")
            except RuntimeError as e:
                log = ""
                md.append(f"- log not read: {e}")
        tail = log.strip().splitlines()[-lines:]
        if tail:
            md += ["```", *tail, "```"]
        elif c.get("bucket") == "cancel" and m and m.group(2) and not any("- failed step:" in x for x in md[-2:]):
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
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text("\n".join(md).rstrip() + "\n", encoding="utf-8")
    print(f"CI: {out}  FAILED: {len(failed)}  BLOCKING: {len(blocking)}  NO-EVIDENCE: {', '.join(no_evidence) or 'NIL'}"
          f"  CANCELLED: {len(cancelled)}")
    return 0


def reviews(rule, count, owners):
    """Approving reviews a rule needs; a code-owner review needs at least one even with a count of 0."""
    return max(int(rule.get(count) or 0), 1 if rule.get(owners) else 0)


def approvals(cwd, base):
    need, src, unread = 0, None, None
    try:
        for r in json.loads(gh(cwd, "api", f"repos/{{owner}}/{{repo}}/rules/branches/{base}") or "[]"):
            n = reviews(r.get("parameters") or {}, "required_approving_review_count", "require_code_owner_review") \
                if r.get("type") == "pull_request" else 0
            if n > need:
                need, src = n, "rules"
    except (RuntimeError, ValueError) as e:
        unread = e  # an older GHES, a 403, the network: the protection may still answer
    try:
        prot = json.loads(gh(cwd, "api", f"repos/{{owner}}/{{repo}}/branches/{base}/protection") or "{}")
        n = reviews(prot.get("required_pull_request_reviews") or {}, "required_approving_review_count",
                    "require_code_owner_reviews")
        if n > need:
            need, src = n, "protection"
    except (RuntimeError, ValueError) as e:
        if "not protected" not in str(e).lower():  # 404 Branch not protected is an answer; 403 is not
            unread = unread or e
    if not need and unread:
        print(f"APPROVALS: UNKNOWN  WHY: {unread}"); return 0
    print(f"APPROVALS: {need}  FROM: {src}" if need else "APPROVALS: 0")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_ci.py", description="TEMPO CI wait")
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("approvals")
    s.add_argument("--base", required=True)
    s.add_argument("--repo", default=".")
    for name in ("watch", "collect"):
        s = sp.add_parser(name)
        s.add_argument("--pr", required=True)
        s.add_argument("--repo", default=".")
        if name == "watch":
            s.add_argument("--poll", type=float, default=60)
            s.add_argument("--max", type=float, default=3600)
            s.add_argument("--require", action="append", default=[])
        else:
            s.add_argument("--out", required=True)
            s.add_argument("--lines", type=int, default=80)
            s.add_argument("--artifact", default="ai-review")
    a = p.parse_args(argv)
    try:
        if a.cmd == "approvals":
            return approvals(a.repo, a.base)
        if a.cmd == "watch":
            return watch(a.repo, a.pr, a.poll, a.max, a.require)
        return collect(a.repo, a.pr, a.out, a.lines, a.artifact)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        print(f"ERROR: {e}"); return 1


if __name__ == "__main__":
    sys.exit(main())
