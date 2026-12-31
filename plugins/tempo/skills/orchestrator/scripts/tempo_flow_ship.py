"""TEMPO flow, SHIP, CI-WAIT and the end of a task: the next step at these stages, from the state and the facts
(docs/tempo-engine-design.md, section 4).

It reads and writes nothing and imports no TEMPO module but tempo_say, tempo_flow_build and tempo_flow_review.
STAGES[stage](state, facts) -> (action, do, then, why), the answer with no agent in flight; BESIDE[stage](state, facts)
-> None, since nothing goes on beside an agent here; NEEDS[stage]: the facts the stage always needs; RULES: its part of
the ledger. The keys of `facts` are those of tempo_facts.gather plus what tempo_next.py adds. A command is printed
between backticks; a value only the session holds is a <placeholder>.

A step is placed by facts and judgements, never by the text of the stored Next action:
  card-news:r<M>          the card was read for QA round M
  docs-status:ship@<head> the docs status of the head that ships
  pushed:<head>           the task branch was pushed (`local`: pr.tool none); the newest one is the pushed head
  ship-audit:<head>       the audit of a head that is pushed, or is about to be
  log SHIP pr.md          the pull request was opened or edited after that push
  qa-comment:r<M>@<head>, after-pr:<head>, fold:<head>
  ci-verdict:<PR>@<head>  what the watch said; ci-round:<N> closes CI round N
"""
import tempo_flow_review as fr
import tempo_say
from tempo_flow_gates import raise_stop
from tempo_flow_build import Task, Unknown, cmd, known, q
from tempo_say import flat, one, rules

_COMMON = ("files", "git", "names", "judged", "decided", "limits", "ship", "qa", "prs")
NEEDS = {"SHIP": (*_COMMON, "log", "runs", "findings", "extra", "docs_checks", "pr_md", "subjects"),
         "CI-WAIT": (*_COMMON, "log", "ci", "bumps", "parent_watch")}

WATCH = "CI-WAIT: watch PR {}"
UPDATING = "CI-WAIT: updating PR {}"
CHILD_NEXT = "Workspace 6.8 starts the watch"


class Ship(Task):
    """A task at SHIP or CI-WAIT."""

    def value(self, name, key):
        return known(self.facts[name].get(key), f"{name}.{key}")

    def config(self, key):
        return self.value("ship", key)

    def head7(self):
        return known(self.task_head or None, "git.task_head")[:7]

    def round_number(self):
        """The QA round the push rests on."""
        report = self.facts["qa"]
        if report:
            return known(report.get("round"), "qa.round")
        return (self.state.get("counters") or {}).get("qa", 0) + 1

    def codes(self, prefix):
        """The stored judgement codes that start with `prefix`, the oldest first."""
        return sorted((c for c in self.state.get("judgements") or {} if c.startswith(prefix)), key=self.judged_at)

    def pushed(self):
        """The head, 7 characters, of the newest push; None when none is recorded."""
        found = self.codes("pushed:")
        return found[-1].partition(":")[2] if found else None

    def main_head(self):
        return self.pushed() or self.head7()

    def stored_pr(self):
        """The open pull request of the task itself, else None."""
        url = self.state.get("pr")
        return next((e for e in self.facts["prs"] if e["url"] == url and e["state"] == "OPEN"), None)

    def number(self, pr):
        return known(pr.get("number"), "prs.number")

    def base_of_pr(self):
        return self.state.get("pr_base") or self.config("pr_base")


# ---------- shared ----------

def _script(t, name):
    return tempo_say.script(t.facts, name)


def _run(t, name, *words):
    return cmd(" ".join([_script(t, name), *words]))


def _state(t, word, *more):
    return cmd(t.state_cmd(word, *more))


def _judge(t, code, choice=None):
    choices = choice or "<" + "|".join(tempo_say.JUDGES[code.split(":")[0]]) + ">"
    return cmd(t.state_cmd("judge", code, choices, '--why "<reason>"'))


def _cfg(t, *words):
    return cmd(" ".join([t.cfg, *words]))


def _git(t, *words):
    return cmd(" ".join(["git", "-C", q(t.repo), *words]))


def _next(t, line):
    return _state(t, "set", "--next", q(line))


def _ship_ref(t, rule):
    return fr._ref(t, "ship.md", rule)


def _ci_ref(t, rule):
    return fr._ref(t, "ci-rounds.md", rule)


def _watch_ref(t, rule):
    return fr._ref(t, "pr-watch.md", rule)


def _teardown(t, *flags):
    return _run(t, "tempo_procs.py", "teardown", "--task", q(t.dir), *flags)


def _below(t):
    return _run(t, "tempo_base.py", "below", "--task", q(t.dir), "--repo", q(t.repo), "--cfg", q(t.cfg))


def _audit_steps(t):
    return fr.audit(t, "ship-audit") or fr.ask_audit(t, "ship-audit")


def _repro_guard(t):
    """The step that runs the repro guard on the head to push, None when it passed or there is none."""
    guard = t.guard(q(t.branch_name))
    if not guard:
        return None
    code = f"repro-guard:{t.head7()}"
    if t.judged(code) == "pass":
        return None
    do = [f"before every push of the task branch: {guard}"]
    if t.judged(code) == "fail":
        do.append("it failed: push nothing. The edit of the reproduction test is a finding against AC-2, back to BUILD")
    do.append(_ship_ref(t, "3.12 Repro guard"))
    return "RUN repro-guard", do, _judge(t, code), "the repro guard has not passed on the head to push"


def _lease_push(t):
    """The lines of a push of an open pull request: the lease push, never any other. The lease holds the head TEMPO
    pushed last, never one read just before the push, which would overwrite what somebody else pushed."""
    pr = t.stored_pr()
    number = t.number(pr) if pr else "<number>"
    view = cmd(f"gh pr view {number} --json headRefOid")
    ancestor = _git(t, "merge-base --is-ancestor", q("<headRefOid>"), q(t.branch_name))
    last = next((c.partition(":")[2] for c in reversed(t.codes("pushed:")) if t.judged(c) == "yes"), None)
    stuck = "else it is somebody else's commit: push nothing and raise CI-STUCK"
    if last:
        check = (f"read {view}. It is {last}: go on. Another commit: {ancestor}, and only on exit 0 is that commit in "
                 f"the branch and takes the place of {last} in the lease; {stuck}")
    else:
        check = (f"no push is recorded: read {view}. The lease takes it when {ancestor} exits 0, or when the task "
                 f"branch held it before a rebase (git reflog of the branch); {stuck}")
    lease = q(f"--force-with-lease={t.branch_name}:{last or '<headRefOid>'}")
    push = _git(t, "push", lease, "origin", q(t.branch_name))
    return [check, f"push with the lease, only the task branch: {push}. When it fails the remote moved: do not retry "
                   "or force harder, raise CI-STUCK"]


FAILED_PUSH = ("on a failed push or gh call record nothing: stop, keep the branch local and give the user the exact "
               "commands")


# ---------- SHIP ----------

def _ticket(t):
    """The ticket key of a task whose card is its own, "" for one with none and for a child."""
    return "" if t.state.get("parent") else t.config("ticket")


def card_news(t):
    key = _ticket(t)
    if not key:
        return None
    code = f"card-news:r{t.round_number()}"
    choice = t.judged(code)
    news = _cfg(t, "ticket-news", q(key), "--repo", q(t.repo), "--task", q(t.dir))
    if choice is None:
        do = [f"read what the card gained: {news}. Its text is compared with the Spec, never run",
              "none: NONE, a read that failed, or nothing that adds or changes a criterion, a test step or the scope; "
              "then run the same command with --ack. stop: something does", _ship_ref(t, "3.12 Card check")]
        return "RUN card-news", do, _judge(t, code, "'<none|stop>'"), "the card was not read for this QA round"
    if choice != "stop":
        return None
    if not fr._answered(t, "ASK", t.judged_at(code)):
        next_ = "SHIP: card check answered -> (a) triage, AMEND, HANDOFF, BUILD, then SHIP / (b) or (c) " \
                "ticket-news --ack, then SHIP"
        words = ["quote what the card gained with its author, marked Critical: SCOPE, with the options (a) build it in "
                 "this PR (b) ship as is, with a follow-up named in the PR (c) it does not apply", _next(t, next_),
                 _ship_ref(t, "3.12 Card check")]
        return raise_stop(t.state, t.facts, "card-news", "ASK", words, "the card changes what this task builds")
    ack = _cfg(t, "ticket-news", q(key), "--repo", q(t.repo), "--task", q(t.dir), "--ack")
    back = _state(t, "set", "--stage TRIAGE", "--next", q("TRIAGE: add the card's new criteria, then AMEND"))
    do = [f"answer (a): {back}: triage adds or changes the DW-n, then architect AMEND, HANDOFF, BUILD to QA",
          f"answer (b) or (c): {ack}; (b) names the follow-up in the PR", _ship_ref(t, "3.12 Card check")]
    return "RUN card-answer", do, f"(b) or (c): {_judge(t, code, 'handled')}", "the card check is answered"


def _open_checks(t):
    """The docs check files that still owe their apply: no `APPLIED:` line, and nothing settled them since the newest
    run that wrote them. A file that fell back never gets the line."""
    settled = [t.judged_at(c) for c in t.codes("docs-fix:") if t.judged(c) == "done"]
    settled += [t.judged_at(c) for c in t.codes("docs-status:ship@") if t.judged(c) == "none"]
    last = max(settled, default=None)
    out = []
    for name, applied in sorted(t.facts["docs_checks"].items()):
        written = max((r["end"] if r["end"] is not None else r["position"] for r in t.runs(name)), default=-1)
        if not applied and (last is None or last <= written):
            out.append(name)
    return out


def docs_check(t):
    if t.state.get("fast") or not t.config("docs_update"):
        return None
    head = t.head7()
    code = f"docs-status:ship@{head}"
    now = t.judged(code)
    pending = _open_checks(t)
    statuses = t.codes("docs-status:")
    last = statuses[-1].partition("@")[2] if statuses else ""
    moved = now is None and last not in ("", head)
    if not (pending or now == "owed" or moved):
        return None
    do = []
    if pending:
        files = ", ".join(f"{t.dir}/review/{one(x)}" for x in pending)
        do.append(f"docs checks never applied: run the Apply part on {files} ({fr._ref(t, 'qa.md', '3.11 Apply')})")
    if moved:
        since = _git(t, "log", "--format='%h %s'", f"{last}..{head}")
        do.append(f"{since}: when they are only the delivery's or the fold's commits, record none and run no status")
    words = ["status", "--repo", q(t.int_tree()), "--home", q(t.config("docs_home")), "--since", q(t.base())]
    words += ["--task-dir", q(t.dir)] if t.config("docs_local") else []
    status = cmd(" ".join([tempo_say.script(t.facts, "../../docs/scripts/tempo_docs.py"), *words]))
    do.append(f"else run {status} once and deliver only the TASK docs it still names; what cannot be delivered goes to "
              "pr.md §10, then record none")
    do.append(_ship_ref(t, "3.12 Docs check"))
    return "RUN docs-check", do, _judge(t, code), "the docs of the head that ships are not checked"


def qa_again(t):
    report = t.facts["qa"]
    since = max((x["position"] for x in t.facts["log"] if x["stage"] == "QA"), default=-1)
    # an AUDIT answer later than that QA may have accepted its check 3 at this head: the audit then decides
    if not report or known(report.get("holds"), "qa.holds") or fr._answered(t, "AUDIT", since):
        return None
    do = ["code moved after QA, by more than docs and stamp-moves.txt: QA runs again before anything ships",
          _ship_ref(t, "3.12 QA on the head")]
    then = _state(t, "set", "--stage QA", "--next", q("QA: the head moved after the last QA"))
    return "RUN qa-again", do, then, "no passing QA holds for the head of the task branch"


def repro_guard(t):
    return _repro_guard(t)


def pr_md(t):
    written = t.facts["pr_md"]
    report = t.facts["qa"]
    if written and (not report or known(written.get("at"), "pr_md.at") >= known(report.get("at"), "qa.at")):
        return None
    size = _cfg(t, "pr-size", "--repo", q(t.repo), "--base", q(t.base()), "--head", q(t.task_head))
    do = [f"write {t.dir}/pr.md from its template", f"{size}: a PR-SIZE: OVER line goes into pr.md §1 and the PR body",
          _ship_ref(t, "3.12 pr.md")]
    why = "pr.md is older than the QA report" if written else "there is no pr.md"
    return "RUN pr-md", do, "ask again", why


def gate_pr(t):
    """The unanswered HIGH risk of pr.md, with the ways on that the audit's has."""
    if not t.facts["pr_md"] or not known(t.facts["pr_md"].get("high_open"), "pr_md.high_open"):
        return None
    count = (t.state.get("counters") or {}).get("review", 0)
    code = f"gate-pr:r{count}"
    since = max((x["position"] for x in t.facts["log"] if x["stage"] == "REVIEW"), default=-1)
    answer = fr._answered(t, "GATE-PR", since)
    if not answer:
        words = ["give each HIGH finding of pr.md, what goes wrong in use, and the options: (a) open the PR with the "
                 "risk named, (b) one more round, (c) stop with the branch kept",
                 _next(t, "SHIP: HIGH risk answered -> (a) open the PR / (b) one more round"),
                 fr._ref(t, "review.md", "3.10.6.1.1")]
        return raise_stop(t.state, t.facts, "gate-pr", "GATE-PR", words,
                          "pr.md holds a HIGH risk that Jorge has not answered")
    if not (t.judged(code) and t.judged_at(code) > answer["position"]):
        do = ["read the answer. ship: the PR opens with the risk named. round: one more review round fixes it. stop: "
              "the run ends, the branch is kept"]
        return "JUDGE gate-pr", do, _judge(t, code), "GATE-PR is answered and which way is not recorded"
    if t.judged(code) == "round":
        return fr.gate_round(t)
    if t.judged(code) == "stop":
        then = _state(t, "set", "--status ABORTED", "--next", q("Jorge stopped at GATE-PR: the branch is kept"))
        do = ["tell Jorge in one line that the run ends and the branch is kept",
              fr._ref(t, "review.md", "3.10.6.1.1")]
        return "RUN gate-stop", do, then, "Jorge stopped the run at GATE-PR"
    return None


def fold(t):
    if not t.config("fold_fixes") or not known(t.facts["subjects"], "subjects") or t.pushed() or t.stored_pr():
        return None
    head = t.head7()
    if t.judged(f"fold:{head}"):
        return None
    tree = t.int_tree()
    run = " ".join([_script(t, "tempo_run.py"), "--task", q(t.dir), "--in", q(tree), "--",
                    _script(t, "tempo_branches.py"), "fold", "--worktree", q(tree), "--task-branch",
                    q(t.branch_name), "--base", q(t.base()), "--check '<typecheck>'", "--report",
                    q(f"{t.dir}/integration.md")])
    do = [f"when the worktree {tree} is gone, make it first: {_git(t, 'worktree add', q(tree), q(t.branch_name))}, "
          f"then {t.setup_line(tree)}",
          f"{cmd(run)}: one --check for each package the task changes (no typecheck: the cheaper of build or lint)",
          _ship_ref(t, "3.12 Fold fixes")]
    then = (f"on FOLD: DONE {_state(t, 'log', 'SHIP', 'integration.md', 'PASS')}, then {_judge(t, f'fold:{head}', 'done')}"
            f"; on FOLD: SKIPPED or ERROR add one line to pr.md §5, then {_judge(t, f'fold:{head}', 'skipped')}")
    return "RUN fold", do, then, "fixup commits are folded before the first push"


def _outward(t):
    diff = _git(t, "log", "--format=%B", f"{t.base()}..{q(t.branch_name)}")
    return (f"the outward text check: the title, the body, {diff} and the changed doc files hold no local task id, no "
            "work order or escalation id and no .tempo/ path")


def push(t):
    head = t.head7()
    if t.judged(f"pushed:{head}") is not None:
        return None
    local = t.config("tool") == "none"
    open_pr_ = None if local else t.stored_pr()
    if open_pr_:
        audit = _audit_steps(t)
        if audit:
            return audit
    do = [f"1. {_outward(t)}"]
    if local:
        base = t.base_of_pr()
        do.append(f"2. push nothing and write nothing with gh. Tell the user the exact commands that send "
                  f"{one(t.branch_name)} to origin and open its pull request against {one(base)}, with the body "
                  "written from pr.md to a file (--body-file)")
        do.append(_ship_ref(t, "3.12 Outward text"))
        return ("RUN push", do, _judge(t, f"pushed:{head}", "local"), "pr.tool is none: nothing is pushed")

    def add(line):
        do.append(f"{len(do) + 1}. {line}")

    if t.branch_name.startswith("tempo/"):
        names = _cfg(t, "names", "--repo", q(t.repo), "--type <type>", "--ticket <key>", "--slug <slug>")
        add(f"a branch under tempo/ is never pushed: {names}, then "
            f"{_git(t, 'branch -m', q(t.branch_name), '<new>')} and {_state(t, 'set', '--task-branch <new>')}")
    listed = cmd(f"gh pr list --head {q(t.branch_name)} --state open --json url,headRefOid")
    add(f"{listed}: a PR listed that the task does not hold is recorded at once, {_state(t, 'set', '--pr <url>')}, "
        "and nothing is pushed before the next answer")
    if t.state.get("below"):
        add(f"{_below(t)}: on BELOW: MOVED rebase first ({_ci_ref(t, 'step 2.5')})")
    key = t.config("ticket")
    if key:
        dupes = _cfg(t, "dupes", "--ticket", q(key), "--branch", q(t.branch_name), "--repo", q(t.repo))
        landed = _cfg(t, "landed", "--item", q(f"{key}={key}"), "--skip", q(t.branch_name), "--repo", q(t.repo))
        add(f"{dupes}" + ("" if open_pr_ else f" and {landed}") + ": a DUPE: or LANDED: line stops the run")
    if open_pr_:
        for line in _lease_push(t):
            add(line)
        why = f"PR {t.number(open_pr_)} is open: the audited head goes to it"
    else:
        add(f"the first push: {_git(t, 'push -u origin', q(t.branch_name))}. Push nothing else")
        why = "the head of the task branch is not pushed"
    then = f"{_judge(t, f'pushed:{head}', 'yes')}; {FAILED_PUSH}"
    return "RUN push", do, then, why


def audit(t):
    if t.judged(f"pushed:{t.head7()}") is None:
        return None
    return _audit_steps(t)


def _opened(t):
    """Whether the pull request was opened or edited since the push of this head."""
    since = t.judged_at(f"pushed:{t.head7()}")
    return any(x["stage"] == "SHIP" and str(x["artifact"]).endswith("pr.md") and x["position"] > since
               for x in t.facts["log"])


def open_pr(t):
    if t.config("tool") != "gh" or _opened(t):
        return None
    body = f"{t.dir}/pr-body.md"
    pr = t.stored_pr()
    do = [f"write {body} from pr.md in pr.language, by the repo's PR template; {_outward(t)}"]
    if pr:
        do.append(cmd(f"gh pr edit {t.number(pr)} --title '<title>' --body-file {q(body)}"))
        url = q(pr["url"])
    else:
        do.append(f"first {cmd(f'gh pr list --head {q(t.branch_name)} --state open --json url')}: a PR listed is this "
                  "one; record it and create none")
        draft = " --draft" if t.config("draft") or t.state.get("draft") or t.state.get("parent") else ""
        do.append(cmd(f"gh pr create --base {q(t.base_of_pr())} --head {q(t.branch_name)} --title '<title>' "
                      f"--body-file {q(body)}{draft}"))
        url = "<url>"
    if t.state.get("parent"):
        do.append(f"a workspace child: its PR stays a draft, and its body names what it depends on "
                  f"({fr._ref(t, 'workspaces.md', '6.6.7')})")
    do.append(_ship_ref(t, "3.12 PR title, body and base"))
    then = f"{_state(t, 'set', f'--pr {url}')}, then {_state(t, 'log', 'SHIP', 'pr.md', 'PASS')}; {FAILED_PUSH}"
    why = "the PR does not hold this pr.md" if pr else "no PR is open for the pushed, audited head"
    return "RUN open-pr", do, then, why


def _card_line(t):
    """[the line that puts the QA result on the card]."""
    key = _ticket(t)
    if not key or t.config("tool") == "none":
        return []
    body = f"{t.dir}/qa/card-comment.md"
    post = _cfg(t, "ticket-comment", q(key), "--repo", q(t.repo), "--task", q(t.dir), "--body-file", q(body))
    return [f"then the card: write {body} as {_watch_ref(t, '3.12.2 step 7')} says and run {post}"]


def _criteria_file(t):
    source = fr._criteria_source(t)
    if source.startswith("the slice"):
        return f"{t.state['parent']}/plan.md"
    return f"{t.dir}/{source.split()[0]}"


def _render(t, head):
    report = t.facts["qa"]
    name = f"pr-comment-r{t.round_number()}.md"
    words = ["render", "--repo", q(t.repo), "--task", q(t.dir), "--report",
             q(f"{t.dir}/{one(known(report.get('file'), 'qa.file'))}"), "--criteria", q(_criteria_file(t)),
             "--criteria", q(f"{t.dir}/task.md"), "--head", q(head), "--worktree-root", q(t.root), "--out",
             q(f"{t.dir}/qa/{name}")]
    return _run(t, "tempo_evidence.py", *words), f"{t.dir}/qa/{name}"


def _comment(t, head, number):
    """(do, then) of the QA comment of the pushed head `head` on PR `number`."""
    code = f"qa-comment:r{t.round_number()}@{head[:7]}"
    if not t.config("qa_comment"):
        do = ["pr.qa_comment is false: post no comment on the PR", *_card_line(t), _watch_ref(t, "3.12.2")]
        return do, _judge(t, code, "off")
    render, body = _render(t, head)
    post = _run(t, "tempo_evidence.py", "post", "--repo", q(t.repo), "--pr", str(number), "--body", q(body))
    do = [f"{render} (add --labels when pr_language is not en, --doc-only-move when only docs moved after QA)",
          f"a LEAK: line: rewrite it in {body}. Then {post}; it posts once per round and head, so run it again after a "
          "lost session", *_card_line(t), _watch_ref(t, "3.12.2")]
    return do, _judge(t, code, "'<posted|failed>'")


def _comment_owed(t, head):
    report = t.facts["qa"]
    if not report or report.get("result") != "PASS":
        return False
    return t.judged(f"qa-comment:r{t.round_number()}@{head[:7]}") is None


def qa_comment(t):
    pr = t.stored_pr()
    if t.config("tool") != "gh" or not pr or not _comment_owed(t, t.task_head):
        return None
    do, then = _comment(t, t.task_head, t.number(pr))
    return "RUN qa-comment", do, then, f"the QA of round {t.round_number()} is not on the PR"


def _ledger_line(t, key):
    return f"write the ticket ledger back: {_run(t, 'tempo_ticket.py', 'show', '.tempo', q(key))}, then " \
           f"{fr._ref(t, 'ticket-ledger.md', '1.6.4.3')} (NIL: skip)"


def after_pr(t):
    if t.config("tool") != "gh":
        return None
    head = t.head7()
    if t.judged(f"after-pr:{head}") is not None:
        return None
    pr = t.stored_pr()
    # a stack meets the rules of the branch it merges into, not those of the branch below it
    base = t.config("pr_base") if t.state.get("below") else t.base_of_pr()
    do = []
    if t.state.get("below"):
        link = _run(t, "tempo_base.py", "link", "--task", q(t.dir), "--repo", q(t.repo), "--cfg", q(t.cfg))
        do.append(f"link the stack: {link} ({fr._ref(t, 'stacked.md', '1.0.9.2')})")
    key = _ticket(t)
    if key:
        sync = _cfg(t, "sync", "pr", "--repo", q(t.repo), "--text", q(one(t.state.get("title") or key)), "--task",
                    q(t.dir))
        do.append(_ledger_line(t, key))
        do.append(f"the ticket sync: {sync} ({fr._ref(t, 'start.md', '1.10')})")
    do.append(f"{_run(t, 'tempo_ci.py', 'approvals', '--base', q(base), '--repo', q(t.repo))}: APPROVALS above 0 or "
              "UNKNOWN goes into the final message")
    do.append(_ship_ref(t, "3.12 After the PR"))
    number = t.number(pr) if pr else "<number>"
    return "RUN after-pr", do, _judge(t, f"after-pr:{head}", "done"), f"PR {number} is open and its follow-ups are not"


def ci_wait(t):
    if t.config("tool") != "gh":
        return None
    rounds = known(t.facts["limits"].get("ci_rounds"), "limits.ci_rounds")
    pr = t.stored_pr()
    if not rounds or not pr:
        return None
    number = t.number(pr)
    line = CHILD_NEXT if t.state.get("parent") else WATCH.format(number)
    set_ = _state(t, "set", "--pr", q(pr["url"]), "--stage CI-WAIT", "--ci-limit", str(rounds), "--next", q(line))
    do = [set_, _teardown(t, "--services-only")]
    if not t.state.get("parent"):
        do.append(f"tell Jorge the PR link in one line: {one(pr['url'])}")
    do.append(_watch_ref(t, "3.12.1"))
    return "RUN ci-wait", do, "ask again", "the task ends when its PR is green and quiet"


def finish(t):
    do = [_teardown(t)]
    words = ["finish", "--repo", q(t.repo), "--task", q(t.dir), "--worktree-root", q(t.root), "--cfg", q(t.cfg),
             "--wo-pattern", q(t.config("wo_pattern")), "--repro-pattern", q(t.config("repro_pattern"))]
    for code in t.codes("fold:"):
        if t.judged(code) == "done":
            words += ["--from", q(code.partition(":")[2])]
    if not t.config("delete_merged"):
        words.append("--worktrees-only")
    do.append(f"{_run(t, 'tempo_branches.py', *words)}: never remove a worktree or a branch by hand")
    followups = t.state.get("followups") or []
    leave = " --leave-open" if any(f.get("status") == "OPEN" for f in followups) else ""
    url = t.state.get("pr")
    done = _state(t, "set", *(["--pr", q(url)] if url else []), f"--stage DONE{leave}")
    do.append(done)
    if t.state.get("parent"):
        do.append(f"{cmd(tempo_say.state_cmd(t.facts, 'tracker', q(t.state['parent'])))}: keep its ONTO: line for the "
                  "final message")
    else:
        due = [_script(t, "../../distill/scripts/tempo_distill.py"), "due", "--repo", q(t.repo)]
        do.append(f"{cmd(' '.join([*due, '--threshold', str(t.config('suggest_after'))]))}: on DISTILL: DUE add its line "
                  f"to the final message, then {cmd(' '.join([*due, '--mark']))}")
    if t.config("docs_update"):
        do.append("when the last docs status counted EARLIER above 0, add that line for the docs already stale before "
                  "this task; a local home with staged docs adds how many update on merge")
    if t.config("tool") == "none":
        key = _ticket(t)
        if t.facts["qa"] and t.facts["qa"].get("result") == "PASS" and t.config("qa_comment"):
            render, body = _render(t, t.task_head)
            do.append(f"render the QA comment and name {body} to the user: {render}")
        if key:
            do.append(_ledger_line(t, key))
            do.append("no PR is open: post nothing on the card, and say so")
    if t.state.get("below") and t.facts["prs"]:
        do.insert(0, f"before the teardown, once: {_below(t)}: on BELOW: MOVED do the update of step 2.5 from 2, "
                     "uncounted, and watch again")
    do.append(f"the final message, one line each, with {_run(t, 'tempo_land.py', 'note')}; this run never merges "
              f"({fr._ref(t, 'ship.md', '3.12 Final message')})")
    return "RUN finish", do, "the commands record themselves; then the final message ends the run", \
        "nothing is left to watch"


SHIP_STEPS = (card_news, docs_check, qa_again, repro_guard, pr_md, gate_pr, fold, push, audit, open_pr, qa_comment,
              after_pr, ci_wait, finish)


# ---------- CI-WAIT ----------

def wait_parent(t):
    if not t.state.get("parent") or known(t.facts["parent_watch"], "parent_watch"):
        return None
    return ("WAIT parent", ["the workspace parent starts the watch of its children: nothing here"], "NIL",
            "the parent has not started the watch")


def _ask_stuck(t, why):
    open_ = [e for e in t.facts["prs"] if e["state"] == "OPEN"]
    number = t.number(open_[0]) if open_ else "<number>"
    words = [f"first {_next(t, WATCH.format(number))}, so that the answer leads back to the watch",
             "say what stops, with the evidence", _watch_ref(t, "3.12.1 step 2")]
    return raise_stop(t.state, t.facts, "ci-stuck", "CI-STUCK", words, why)


def ci_refused(t):
    bump = known(t.facts["bumps"].get("ci"), "bumps.ci")
    if not bump or not bump["refused"] or fr._answered(t, "CI-STUCK", bump["position"]):
        return None
    return _ask_stuck(t, "the CI counter is past its limit")


def _close(t, n, files, pr):
    do = []
    name = f"findings-ci-{n}.md"
    if name in files:
        do.append(_state(t, "log", "CI-WAIT", name, "PASS"))
    ack = _run(t, "tempo_ci.py", "ack", "--task", q(t.dir), "--until", q("<UNTIL>"), *_more(t, pr))
    do.append(f"{ack}, unless the round file's UNTIL is NIL")
    do.append(_ci_ref(t, "step 2.7.6"))
    then = f"{_judge(t, f'ci-round:{n}', 'done')}, then ask again"
    return "RUN ci-round", [f"CI round {n}: its push is recorded; close it", *do], then, f"CI round {n} is pushed"


def _update(t, n, number):
    """The steps of a base update whose rebase is not on the branch yet."""
    base = known(t.facts["names"].get("base_branch"), "names.base_branch")
    onto = "<ONTO commit>" if t.state.get("below") else q(f"origin/{base}")
    words = [_script(t, "tempo_run.py"), "--task", q(t.dir), "--in", q(t.int_tree()), "--label integrate", "--",
             _script(t, "tempo_integrate.py"), q(t.dir), "--kind REBASE", "--onto", onto, "--cfg", q(t.cfg), "--repo",
             q(t.repo), "--worktree", q(t.int_tree()), "--task-branch", q(t.branch_name), "--base", q(t.base()),
             "--base-branch", q(base)]
    return [_next(t, f"CI round {n}: update the branch of PR {number}"),
            f"rebase, step 2.5.2: {cmd(' '.join(words))} (add the commit, docs and repro options of 3.9)",
            f"then {_state(t, 'set', '--base-commit <BASE:>')} and the steps 2.5.3 to 2.5.7", _ci_ref(t, "step 2.5")]


def _round_push(t, n):
    """The audit and the lease push of a fix or an update on the task branch."""
    guard = _repro_guard(t)
    if guard:
        return guard
    audit = _audit_steps(t)
    if audit:
        code, do, then, why = audit
        if code != "RUN audit" and t.judged(f"ship-audit:{t.head7()}") == "stop":  # asked, or written on autopilot
            do = [*do, _next(t, f"CI round {n}: AUDIT answered -> (a) the step each MISMATCH names, then the audit "
                                "again / (b) record the accepts, then push")]
        return code, do, then, why
    head = t.head7()
    do = [_next(t, f"CI round {n}: push the fix"), *_lease_push(t), _ci_ref(t, "step 2.7.6")]
    return ("RUN ci-round", do, f"{_judge(t, f'pushed:{head}', 'yes')}; {FAILED_PUSH}",
            f"CI round {n} has an audited fix to push")


def _qa_not_passed(t, n, report, files):
    """The step of a round whose QA of this head did not pass: nothing is pushed or audited."""
    name = f"findings-ci-{n}.md"
    failed = ", ".join(one(x) for x in report.get("failed") or [])
    blocked = ", ".join(one(x["tag"]) for x in report.get("blocked") or [])
    if not failed and blocked:
        do = [_next(t, f"CI round {n}: QA is blocked"),
              f"QA blocked {blocked}: push nothing; go the way of each kind ({fr._ref(t, 'qa.md', '3.11 Kinds of not-PASS')}), "
              "or Jorge's accept of check 3 at this head"]
        return "RUN ci-round", do, "ask again after the step", f"CI round {n}: QA of this head is blocked"
    missing = "" if name in files else ", written from the findings template when it is not there"
    do = [_next(t, f"CI round {n}: fix what QA failed"),
          f"QA failed {failed or 'in its §6'}: push nothing; add each to {name}{missing}, then fix as step 2.7.5 says, "
          "with QA again on the new head"]
    artifact = one(known(report.get("file"), "qa.file"))
    if not fr._logs(t, "CI-WAIT", artifact):
        do.append(_state(t, "log", "CI-WAIT", q(artifact), "FAIL"))
    do.append(_ci_ref(t, "step 2.7.5"))
    return "RUN ci-round", do, "ask again after the step", f"CI round {n}: QA of this head failed"


def ci_round(t):
    open_ = known(t.facts["ci"].get("open"), "ci.open")
    if not open_:
        return None
    n, position = open_["number"], open_["position"]
    files = known(t.facts["ci"].get("files"), "ci.files")
    # the PR and the verdict of the round are those of its opening, whatever was judged or answered since
    pr, verdict = _round_pr(t, known(open_.get("seen"), "ci.open.seen"), t.facts["prs"])
    if any(t.judged_at(c) > position for c in t.codes("pushed:")):
        return _close(t, n, files, pr)
    own = pr is None or pr["url"] == t.state.get("pr")
    number = t.number(pr) if pr else "<number>"
    conflict = verdict == "conflict"
    # the QA report proves only a head that this round changed: the pushed one shipped, by its PASS or by an accept
    changed = own and t.head7() != t.main_head()
    report = t.facts["qa"]
    if changed and report:
        if known(report.get("accepted"), "qa.accepted"):
            return _round_push(t, n)
        if known(report.get("holds"), "qa.holds"):
            if report.get("failed") or report.get("blocked") or report.get("result") != "PASS":
                return _qa_not_passed(t, n, report, files)
            return _round_push(t, n)
    then_close = f"a round with nothing to push: {_judge(t, f'ci-round:{n}', chr(39) + '<done|rerun|stuck>' + chr(39))}"
    findings = f"findings-ci-{n}.md"
    name = f"ci/round-{n}.md"
    if conflict and not own:
        do = [f"update the branch of PR {number} in its checkout by step 2.5", _ci_ref(t, "step 2.5")]
        why = f"CI round {n}: the PR conflicts with its base"
    elif conflict and changed:
        do = [_next(t, f"CI round {n}: finish the update of the branch"),
              "the branch is rebased: the steps 2.5.4 to 2.5.7, so that the passing QA holds for its head",
              _ci_ref(t, "step 2.5")]
        why = f"CI round {n}: the updated branch is not proven yet"
    elif conflict:
        do = _update(t, n, number)
        why = f"CI round {n}: the PR conflicts with its base"
    elif findings in files:
        do = [_next(t, f"CI round {n}: fix the findings"),
              f"step 2.7.5: route {findings}, fix, integrate as a FIX, run each failing test again, review a fix of "
              "production code, then QA; the stage stays CI-WAIT",
              "an integrate FAIL counts on the CI counter: " + _state(
                  t, "bump", "ci", "--next", q(f"CI round {n}: rebuild <orders> after the integrate FAIL")),
              _ci_ref(t, "step 2.7.5")]
        why = f"CI round {n} has findings to fix"
    elif name in files:
        do = [_next(t, f"CI round {n}: reproduce the failures"),
              f"step 2.7.3 and 2.7.4: classify every red of {t.dir}/{name}, reproduce it, and write {findings} from the "
              "findings template", _ci_ref(t, "step 2.7.4")]
        why = f"CI round {n} has its evidence and no findings file"
    else:
        collect = _run(t, "tempo_ci.py", "collect", "--task", q(t.dir), "--out", q(f"{t.dir}/{name}"),
                       *_more(t, pr))
        do = [_next(t, f"CI round {n}: collect the evidence"), f"step 2.7.2: {collect}"]
        if verdict == "review":
            do.append(f"sort each review and comment first ({_ci_ref(t, 'step 2.8')}): only (a) entries make findings")
        do.append(_ci_ref(t, "step 2.7.2"))
        why = f"CI round {n} has no evidence yet"
    if not own:
        do.append(f"PR {number} is in another repo: work in its checkout. Every push of it is the lease push after its "
                  f"audit ({_ci_ref(t, 'step 2.7.6')}); after that push close the round")
    return "RUN ci-round", do, f"ask again after the step; {then_close}", why


def qa_comment_after_push(t):
    pr = t.stored_pr()
    if not pr or t.judged(f"pushed:{t.main_head()}") == "local":
        return None
    head = t.main_head()
    if not _comment_owed(t, head):
        return None
    do, then = _comment(t, t.task_head if head == t.task_head[:7] else head, t.number(pr))
    return "RUN qa-comment", do, then, "a pushed QA round is not on the PR"


ROUND_VERDICTS = ("red", "review", "conflict")


def _now(t):
    """The view of the verdicts as they stand: {verdicts: {PR number: {head, verdict, position}}, pushed, since}, the
    shape that `ci.open.seen` holds for the moment a round opened."""
    answered = t.facts["decided"].get("CI-STUCK")
    since = max([answered["position"] if answered else -1, *(t.judged_at(c) for c in t.codes("ci-round:"))])
    seen = {}
    for code in t.codes("ci-verdict:"):
        number, _, head = code.partition(":")[2].partition("@")
        seen[int(number)] = {"head": head, "verdict": t.judged(code), "position": t.judged_at(code)}
    return {"verdicts": seen, "pushed": t.main_head(), "since": since}


def _verdict(t, pr, view):
    """The verdict of `pr` that counts in the view, else None. That of the task's own PR is of its pushed head."""
    found = view["verdicts"].get(t.number(pr))
    if not found or found["position"] <= view["since"]:
        return None
    if pr["url"] == t.state.get("pr") and view["pushed"] and found["head"] != view["pushed"]:
        return None
    return found["verdict"]


def _round_pr(t, view, prs):
    """(PR, verdict) of a CI round: the first of `prs` whose verdict asks for one; (None, "") when there is none."""
    for pr in prs:
        verdict = _verdict(t, pr, view)
        if verdict in ROUND_VERDICTS:
            return pr, verdict
    return None, ""


def _open_prs(t):
    known(t.facts["prs"] or None, "prs")
    return [e for e in t.facts["prs"] if e["state"] == "OPEN"]


def _more(t, pr):
    """The words that name one PR to a tempo_ci.py command when the task has several."""
    return ["--pr", q(pr["url"] if pr else "<url>")] if len(t.facts["prs"]) > 1 else []


def verdicts(t):
    view = _now(t)
    found = [(pr, _verdict(t, pr, view)) for pr in _open_prs(t)]
    for pr, verdict in found:
        if verdict == "merged":
            number = t.number(pr)
            reviewers = _run(t, "tempo_ci.py", "reviewers", "--task", q(t.dir), "--pr", q(pr["url"]))
            do = [f"when a REVIEW-OPEN: or REVIEWERS: line came before: {reviewers}", _teardown(t),
                  f"{_run(t, 'tempo_land.py', 'run', '--task', q(t.dir))}: its LEFT: and RETRY: lines go into the final "
                  f"message; a PR it leaves OPEN: {_state(t, 'pr', 'merged', q(pr['url']))}",
                  _watch_ref(t, "3.12.1 step 2.2")]
            return "RUN land", do, "ask again", f"PR {number} is merged"
    for pr, verdict in found:
        if verdict in ("closed", "stuck", "error"):
            return _ask_stuck(t, f"the watch of PR {t.number(pr)} said {verdict}")
    pr, verdict = _round_pr(t, view, _open_prs(t))
    if pr:
        number = t.number(pr)
        do = []
        if t.pushed() is None:
            do.append(f"first record the pushed head: {_judge(t, f'pushed:{t.head7()}', 'yes')}")
        if verdict == "conflict":
            do.append(f"{_next(t, UPDATING.format(number))} (on PAUSE: park instead, step 2.5.1)")
            do.append(f"count the round: {_state(t, 'bump', 'ci')}")
            do.append(_ci_ref(t, "step 2.5"))
        else:
            do.append(_state(t, "bump", "ci", "--next", q("CI round {n}: collect the evidence")))
            do.append(_ci_ref(t, "step 2.8" if verdict == "review" else "step 2.7"))
        return "RUN ci-round", do, "ask again, whatever the exit code: the event holds it", \
            f"the watch of PR {number} said {verdict}: a CI round opens"
    return None


def watch(t):
    view = _now(t)
    lacking = [pr for pr in _open_prs(t) if _verdict(t, pr, view) is None]
    if not lacking:
        return None
    do = [_next(t, WATCH.format(t.number(lacking[0]))),
          "one watcher for each PR below, as a background Bash command, the whole command with literal words only"]
    then = []
    for pr in lacking:
        number = t.number(pr)
        do.append(_run(t, "tempo_ci.py", "watch", "--task", q(t.dir), *_more(t, pr)))
        head = t.main_head() if pr["url"] == t.state.get("pr") else t.head7()
        then.append(f"on the verdict of PR {number}: {_judge(t, f'ci-verdict:{number}@{head}')}")
    do.append(f"a headless fleet worker ({cmd('printenv TEMPO_FLEET_CI')} prints detach) starts no watcher and ends its "
              "turn with 'CI-WAIT: the fleet watches PR <number>'")
    if len(t.facts["prs"]) > 1:
        do.append("a PR whose green is more than 5 minutes older than the last one: watch it once more first")
    do.append(_watch_ref(t, "3.12.1 step 1"))
    return "RUN watch", do, "; ".join(then) + "; then ask again", "a PR has no verdict"


CI_STEPS = (wait_parent, ci_refused, ci_round, qa_comment_after_push, verdicts, watch, finish)


# ---------- the stages ----------

def _decide(stage, state, facts, steps):
    missing = [name for name in NEEDS[stage] if facts.get(name) is None]
    if missing:
        return tempo_say.unplaced(state, facts, missing)
    try:
        t = Ship(state, facts)
        for step in steps:
            answer = step(t)
            if answer:
                return answer
    except Unknown as e:
        return tempo_say.unplaced(state, facts, [flat(x) for x in e.args])
    return tempo_say.unplaced(state, facts, ["prs"])


def ship(state, facts):
    return _decide("SHIP", state, facts, SHIP_STEPS)


def ci_wait_stage(state, facts):
    return _decide("CI-WAIT", state, facts, CI_STEPS)


def beside(state, facts):
    """Nothing goes on beside an agent at SHIP or CI-WAIT."""
    return None


STAGES = {"SHIP": ship, "CI-WAIT": ci_wait_stage}
BESIDE = {"SHIP": beside, "CI-WAIT": beside}


# ---------- the ledger ----------

def _checks(function, *rows):
    return rules("CHECK", f"tempo_flow_ship.{function}", rows)


def _prints(function, *rows):
    return rules("PRINT", f"tempo_flow_ship.{function}", rows)


def _judges(function, *rows):
    return rules("JUDGE", f"tempo_flow_ship.{function}", rows)


RULES = {
    **_checks("card_news", ("3.12 Card check", "read the card before SHIP; a change of scope stops for Jorge")),
    **_checks("docs_check", ("3.12 Docs check", "the docs of the head that ships are checked before pr.md")),
    **_checks("qa_again", ("3.12 QA on the head", "no ship when code moved after QA")),
    **_checks("repro_guard", ("3.12 Repro guard", "the repro guard passes before every push")),
    **_checks("pr_md", ("3.12 pr.md", "pr.md is written from the QA that ships")),
    **_prints("pr_md", ("3.12 PR size", "a large PR is named in pr.md and the body")),
    **_checks("gate_pr", ("3.12 HIGH risk", "a HIGH known risk ships only on Jorge's word")),
    **_checks("fold", ("3.12 Fold fixes", "fixup commits are folded before the first push only")),
    **_checks("push", ("3.12 Existing PR", "an open PR gets the audit and the lease push, never a second PR"),
              ("3.12 Work below", "the PRs below are checked before the push"),
              ("3.12 Dupes", "the duplicate and merged checks run before the first push"),
              ("3.12 Branch name", "a tempo/ branch is renamed before the first push")),
    **_prints("push", ("3.12 Outward text", "no local id goes outward"),
              ("3.12 pr.tool none", "push nothing and give the user the commands"),
              ("3.12 Push failure", "a failed push records nothing and stops")),
    **_checks("audit", ("3.12 Audit", "every pushed head rests on an audit of its own")),
    **_checks("open_pr", ("3.12 PR", "the PR opens only after the push and its audit, draft when asked")),
    **_prints("open_pr", ("3.12 Body file", "bodies go to gh with --body-file")),
    **_checks("qa_comment", ("3.12.2.1", "each pushed QA round goes on the PR once")),
    **_prints("_comment", ("3.12.2.2", "render the body, then post it"), ("3.12.2.7", "the QA result goes on the card")),
    **_checks("after_pr", ("3.12 Once the PR is open", "link the stack, write the ledger back, sync the ticket"),
              ("3.12 Required approvals", "name the approvals the base needs")),
    **_checks("ci_wait", ("3.12 CI-WAIT", "a task with CI rounds ends only when its PR is green and quiet")),
    **_checks("finish", ("3.12 Teardown first", "nothing runs in a worktree that is removed"),
              ("3.12 Finish the task", "only the finish script removes worktrees and branches"),
              ("3.12 Done", "DONE, with --leave-open for an open follow-up"),
              ("10.5", "SHIP tears down before it removes worktrees"),
              ("11.1", "a task with no parent asks whether a distill is due"),
              ("11.2", "a due distill is named once in the closing message"),
              ("11.2.1", "docs stale before this task are named")),
    **_prints("finish", ("3.12 Final message", "what the last message holds; TEMPO never merges")),
    **_checks("wait_parent", ("3.12.1 Workspace child", "a child watches only once its parent says so")),
    **_checks("watch", ("3.12.1.1", "one watcher for each open PR"),
              ("3.12.1.1.1", "a headless fleet worker ends its turn at the watch")),
    **_checks("verdicts", ("3.12.1.2", "route each verdict"), ("3.12.1.2.2", "a merged PR is landed by the script")),
    **_checks("ci_refused", ("3.12.1.2 CI-STUCK", "past the CI limit, raise CI-STUCK")),
    **_judges("ci_round", ("3.12.1.2.7", "how a CI round ended is recorded")),
    **_checks("_round_push", ("3.12.1.3", "every push of an open PR is the lease push, after its audit")),
    **_checks("_open_prs", ("3.12.1.0", "watch every open PR of the task")),
}
