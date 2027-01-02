"""TEMPO flow, REVIEW and QA: the next step of a task at these stages, from its state and facts
(docs/tempo-engine-design.md, section 4).

It reads and writes nothing and imports no TEMPO module but tempo_say and tempo_flow_build. STAGES[stage](state, facts)
-> (action, do, then, why), the answer with no agent in flight; BESIDE[stage](state, facts) -> the same, or None when
nothing goes on beside the agents in flight; NEEDS[stage]: the facts the stage always needs; RULES: its part of the
ledger. The keys of `facts` are those of tempo_facts.gather plus what tempo_next.py adds.

audit(t, code), ask_audit(t, code) and gate_round(t) are the audit of one head, `code` being the judgement it is recorded as: `audit`
on the head QA checked, `ship-audit` on the head of the task branch. audit() is the run of it when one is owed,
ask_audit() the question or judgement a `high` or `stop` result waits for; both None once the audit passed or was
accepted. A caller asks audit() first.

The steps tell agents apart by their output file:
  reviewer-<lens>-<round>, review/<lens>-<round>.md       a reviewer of a round (r<N>, qa<K>)
  reviewer-check-<round>, review/check-<round>.md         its HIGH check
  qa, qa-r<M>.md                                          the QA agent of QA round M
  reviewer-docs-<n>-<k>, review/docs-delivery-<n>-<k>.md  a docs check of delivery round n
"""
import re

import tempo_say
from tempo_flow_gates import raise_stop
from tempo_flow_build import Task, Unknown, _leaf, cmd, known, q
from tempo_say import flat, one, rules

_COMMON = ("files", "orders", "runs", "log", "git", "names", "judged", "decided", "limits", "ship", "bumps", "findings")
NEEDS = {"REVIEW": (*_COMMON, "review", "extra"),
         "QA": (*_COMMON, "qa", "criteria", "docs_checks")}

# The kinds of a BLOCKED line that only Jorge's answer to MISSING-SOURCE unblocks.
SOURCE_KINDS = ("ENVIRONMENT", "FLAKY", "MOCKED", "MISSING-SOURCE")
CHECKS = r"(?:qa-r\d+|docs-delivery-\d+-\d+)\.md"  # the outputs of a QA agent and of a docs check


class Stage(Task):
    """A task at REVIEW or QA."""

    def __init__(self, state, facts):
        super().__init__(state, facts)
        self.counters = state.get("counters") or {}
        self.n = self.counters.get("review", 0)
        self.m = _qa_round(self)

    def value(self, name, key):
        return known(self.facts[name].get(key), f"{name}.{key}")


# ---------- shared ----------

def _count(t):
    return (t.state.get("counters") or {}).get("review", 0)


def _script(t, name):
    return tempo_say.script(t.facts, name)


def _state(t, word, *more):
    return cmd(t.state_cmd(word, *more))


def _judge(t, code, choices=None):
    choices = "|".join(choices or tempo_say.JUDGES[code.split(":")[0]])
    return cmd(t.state_cmd("judge", code, f"<{choices}>", '--why "<reason>"'))


def _ref(t, name, rule):
    return f"read {t.facts['skill']}/references/{name}, {rule}"


def _answered(t, kind, since):
    """Jorge's (or autopilot's) answer to a `kind` stop, when it is later than the position `since`."""
    answer = t.facts["decided"].get(kind)
    return answer if answer and answer["position"] > since else None


def _judged_since(t, code, since):
    return t.judged(code) is not None and t.judged_at(code) > since


def _bump(t):
    """The newest `bump review`; an empty one when none was ever run."""
    bump = known(t.facts["bumps"].get("review"), "bumps.review")
    return bump or {"refused": 0, "position": -1}


def _logs(t, stage, artifact=None, to=None):
    """The positions of the log entries of `stage`, of the artifact and the next stage when they are given."""
    return [x["position"] for x in t.facts["log"] if x["stage"] == stage
            and (artifact is None or _leaf(x["artifact"]) == artifact) and (to is None or x["to"] == to)]


def hard_stop(t):
    """Whether review reached its Hard stop (3.10.6): no fix round opens and what is open is a known risk."""
    n, limit = _count(t), (t.state.get("counters") or {}).get("review_limit")
    if _bump(t)["refused"] == 2 and limit \
            and n + 1 > limit + (t.state.get("counters") or {}).get("review_extensions", 1):
        return True
    # a log back to BUILD after the judgement is the round Jorge reopened at GATE-PR
    return any(t.judged(code) == "ship" and not any(p > t.judged_at(code) for p in _logs(t, "REVIEW", to="BUILD"))
               for code in (f"loop-limit:r{n}", f"fix-chain:r{n}"))


def _current(t):
    """The findings the routing rows read: those of the round counted now, and at the Hard stop the newest ones."""
    found = t.facts["findings"]
    return found if found and (found.get("round") == _count(t) or hard_stop(t)) else None


def _undone(found):
    return [x for x in found["set_aside"] if x["ruling"].lstrip(" *`").upper().startswith("UNDO")]


def _blockers(t, found):
    """What blocks: the blocking findings, without a READING one Jorge keeps, and the rulings that are UNDO."""
    kept = found["reading"] if t.judged(f"reading:r{_count(t)}") == "keep" else 0
    return found["blocking"] - kept + len(_undone(found))


def _flying(t, pattern):
    """The ids of the agents in flight whose output file the pattern names."""
    return [one(aid) for aid, a in t.agents.items() if re.fullmatch(pattern, _leaf(a.get("output")))]


def _git(t, *words):
    return cmd(" ".join(["git", "-C", q(t.repo), *words]))


def _sensitive(t, start):
    return cmd(f"{_script(t, 'tempo_sensitive.py')} --repo {q(t.repo)} --base {q(start)} --head {q(t.task_head)}")


def _int_tree_line(t):
    tree = t.int_tree()
    return (f"when the worktree {tree} is gone, make it first: {_git(t, 'worktree add', q(tree), q(t.branch_name))}, "
            f"then {t.setup_line(tree)}")


def _criteria_source(t):
    files = t.facts["files"]
    if t.state.get("flow") == "BUG":
        return "repro.md §5"
    if "spec.md" in files:
        return "spec.md §3"
    return "the slice of the parent's plan.md" if t.state.get("parent") else "wo-01.md §2"


def _inputs(t, *names):
    files = t.facts["files"]
    return [x for x in dict.fromkeys(names) if x in files]


# ---------- the review rounds ----------

def _held(t):
    """Whether the count of the round was taken before its review (an integrate FAIL or LOOP-LIMIT)."""
    return bool((t.state.get("counters") or {}).get("review_held"))

def _counted(t):
    """Whether the round of counters.review is counted and reviewers may run for it."""
    n = t.n
    return (n > 0 and not _held(t) and not hard_stop(t)
            and not _logs(t, "REVIEW", f"findings-r{n}.md"))


def _unmerged(t):
    return _counted(t) and t.facts["findings"].get("round") != t.n


def count_round(t):
    if hard_stop(t):
        return None
    bump, n = _bump(t), t.n
    if bump["refused"] == 1:
        code = f"loop-limit:r{n}"
        if not _judged_since(t, code, bump["position"]):
            return None
        # `plan`: the re-spec was logged; `ship`: GATE-PR gave one more round
        back = any(p > t.judged_at(code) for p in _logs(t, "REVIEW", to="BUILD"))
        if not (t.judged(code) == "round" or (t.judged(code) in ("plan", "ship") and back)):
            return None
    elif n > 0 and not _held(t) and not _logs(t, "REVIEW", f"findings-r{n}.md"):
        return None
    do = ["count the round before any reviewer starts; the event holds the exit code, so ask again after any of them",
          _ref(t, "review.md", "3.10.1 and 3.10.2")]
    return ("RUN count-round", do, f"{_state(t, 'bump', 'review')}, then ask again",
            "no review round is open for this work")


def ask_loop_limit(t):
    bump = _bump(t)
    if bump["refused"] != 1 or _answered(t, "LOOP-LIMIT", bump["position"]) \
            or _judged_since(t, f"loop-limit:r{t.n}", bump["position"]):
        return None
    return raise_stop(t.state, t.facts, "loop-limit", "LOOP-LIMIT",
                [f"run no reviewer before the answer; {_ref(t, 'review.md', '3.10.2')}"],
                f"review round {t.n} is past the limit {t.counters.get('review_limit')}")


def judge_loop_limit(t):
    bump = _bump(t)
    answer = _answered(t, "LOOP-LIMIT", bump["position"])
    code = f"loop-limit:r{t.n}"
    if bump["refused"] != 1 or not answer \
            or (_judged_since(t, code, answer["position"]) and t.judged(code) in ("round", "ship", "plan")):
        return None
    do = ["read the answer in its esc file. round: review this round. ship: no more review, what is open ships as "
          "known risks. plan: back to the plan first"]
    return ("JUDGE loop-limit", do, _judge(t, code, ("round", "ship", "plan")),
            "LOOP-LIMIT is answered and which way is not recorded")


def _extra_file_back(t):
    """The findings file of an Extra or a CI round that the newest log of REVIEW sent back to BUILD, "" for any other one."""
    logs = [x for x in t.facts["log"] if x["stage"] == "REVIEW"]
    name = _leaf(logs[-1]["artifact"]) if logs and logs[-1]["to"] == "BUILD" else ""
    return name if re.fullmatch(r"findings-(?:qa-\d+|ci-\d+-review)\.md", name) else ""


def _round_kind(t):
    """`full` or `narrow` for round N, None while the amendment before it has to be judged."""
    if _extra_file_back(t):
        return "full"
    n = t.n
    judged = t.judged(f"round-kind:{n}")
    if judged in ("full", "narrow"):
        return judged
    if n <= 1 or t.value("review", "prev_head") == "":
        return "full"
    limit = known(t.facts["limits"].get("narrow_fix_lines"), "limits.narrow_fix_lines")
    if t.value("review", "fix_lines") > limit or t.judged(f"fix-chain:r{n - 1}") in ("plan", "cut"):
        return "full"
    since = max(_logs(t, "REVIEW", f"findings-r{n - 1}.md"), default=-1)
    return None if t.architect_after(since) else "narrow"


def judge_round_kind(t):
    if not _unmerged(t) or _round_kind(t) is not None:
        return None
    do = [f"an architect amended since round {t.n - 1}: did a criterion Jorge approved change? full: it did. "
          "narrow: it did not", _ref(t, "review.md", "3.10.3")]
    return ("JUDGE round-kind", do, _judge(t, f"round-kind:{t.n}"),
            f"the kind of review round {t.n} is not judged")


def _reviewer(t, lens, tag, kind, start, previous, fixes):
    """The prompt call of one reviewer of the round `tag`, on the diff up to the task branch head."""
    depth = t.value("review", "depth")
    fields = [("lens", lens.upper()), ("base", t.base()), ("head", t.task_head),
              ("integration worktree", t.int_tree()), ("previous round head", previous or "NIL"), ("kind", kind),
              ("depth", depth), ("criteria source", _criteria_source(t)),
              ("targets", "<the targets: entries of the config, or NIL>")]
    inputs = [*_inputs(t, "spec.md", "repro.md"), *([fixes] if fixes else [])]
    if _criteria_source(t) == "wo-01.md §2":
        inputs += _inputs(t, "wo-01.md")
    if lens == "spec" or (lens == "correctness" and depth in ("QUICK", "SLICE")):
        inputs += _inputs(t, "task.md", "decisions.md")
    if lens == "spec" and kind == "FULL":
        inputs += sorted(x for x in t.facts["files"] if re.fullmatch(r"review/order-\d+\.md", x))
    if lens == "security":
        fields.append(("SENSITIVE lines", "<the SENSITIVE: lines of the command above, or NIL>"))
    if t.value("ship", "docs_local"):
        fields.append(("task folder", t.dir))
    label = f"reviewer-{lens}-{tag}"
    return t.prompt("reviewer", label, f"review/{lens}-{tag}.md", inputs=inputs, fields=fields), label


def _reviewers(t, code, lenses, tag, kind, start, previous, fixes, why):
    """The step that starts the reviewers `lenses` of one round."""
    diff = f"{start}...{t.task_head}" if kind == "FULL" else f"{start}..{t.task_head}"
    do = [f"first {_git(t, 'diff', '--shortstat', q(diff))}: when it prints nothing, review nothing, since the base or "
          "head is wrong; find the right commits and ask again"]
    depth = t.value("review", "depth")
    if int(t.state.get("flow_rules") or 1) >= 2 and depth != "SLICE":
        do.append(f"{_sensitive(t, start)}: its SENSITIVE: lines go into the SECURITY reviewer's field")
    calls = [_reviewer(t, lens, tag, kind, start, previous, fixes) for lens in lenses]
    do += [line for line, _ in calls]
    if t.state.get("lane") in ("S", "M") and t.value("review", "diff_lines") <= 150:
        do.append("150 changed lines or fewer: pass model: sonnet to the correctness and spec reviewers")
    if t.state.get("fast"):
        do.append(f"fast lane: the one reviewer also runs the criteria, READING and DOCS checks; "
                  f"{_ref(t, 'fast-lane.md', 'step 5')}")
    do.append("a reviewer that replies EMPTY DIFF or FILES: 0/<n> reviewed nothing: start it once more with the same "
              "prompt and the commits checked; a second such reply stops the round")
    do.append(_ref(t, "review.md", "3.10.4"))
    then = f"send them all in one message, then {t.started(*(label for _, label in calls))}"
    return code, do, then, why


def _missing(t, lenses, raw, tag):
    return [x for x in lenses if f"{x}-{tag}.md" not in raw and not t.flight(f"{x}-{tag}.md")]


def _after_pr(t):
    """[the line for a round that fixes what came after the PR opened (3.10.7)]: its findings are in no fact."""
    if not any(re.fullmatch(r"findings-ext-\d+\.md", x) for x in t.facts["files"]):
        return []
    return ["when this round fixes a findings-ext-<n>.md: each reviewer of a NARROW round gets that file in place of an "
            "earlier findings file, and the merge takes --prev-head, the head its fix started from "
            f"({t.facts['skill']}/references/pr-changes.md, 3.10.7)"]


def reviewers(t):
    if not _unmerged(t):
        return None
    kind = _round_kind(t)
    if kind is None:
        return None
    tag = f"r{t.n}"
    lenses = known(t.value("review", "lenses").get(kind), f"review.lenses.{kind}")
    missing = _missing(t, lenses, t.value("review", "raw"), tag)
    if not missing:
        return None
    previous = t.value("review", "prev_head")
    narrow = kind == "narrow"
    code, do, then, why = _reviewers(t, "AGENT reviewers", missing, tag, kind.upper(),
                                     previous if narrow else t.base(), previous,
                                     f"findings-r{t.n - 1}.md" if narrow else _extra_file_back(t),
                                     f"round {t.n} owes {', '.join(missing)}")
    return code, [*do, *_after_pr(t)], then, why


def _high_check(t, tag, why):
    output = f"review/check-{tag}.md"
    if t.flight(f"check-{tag}.md"):
        return None
    raws = sorted(x for x in t.facts["files"] if re.fullmatch(rf"review/(?:correctness|security|spec)-{tag}\.md", x))
    fields = [("lens", "HIGH-CHECK"), ("base", t.base()), ("head", t.task_head),
              ("names", "<the <LENS> C-n names of the HIGH candidates>")]
    line = t.prompt("reviewer", f"reviewer-check-{tag}", output,
                    inputs=[*raws, *_inputs(t, "task.md", "spec.md", "decisions.md")], fields=fields)
    do = [line, _ref(t, "review.md", "3.10.4")]
    return "AGENT high-check", do, f"start it, then {t.started(f'reviewer-check-{tag}')}", why


def _all_raw(t):
    """Whether every raw file that round N owes is there and no findings file of it."""
    if not _unmerged(t):
        return False
    kind = _round_kind(t)
    if kind is None:
        return False
    lenses = known(t.value("review", "lenses").get(kind), f"review.lenses.{kind}")
    raw = t.value("review", "raw")
    return all(f"{x}-r{t.n}.md" in raw for x in lenses)


def high_check(t):
    if not _all_raw(t):
        return None
    check = t.value("review", "check")
    if known(check.get("unread"), "review.check.unread") or not known(check.get("open"), "review.check.open"):
        return None
    return _high_check(t, f"r{t.n}", "a HIGH candidate has no second look")


def _merge_call(t, *more):
    return cmd(" ".join([_script(t, "tempo_findings.py"), "merge", q(t.dir), *more]))


MERGE_THEN = ("then ask again. An INCOMPLETE: line: continue the reviewer it names with that line, never fill the field "
              "yourself")


def merge_findings(t):
    if not _all_raw(t):
        return None
    kind = ["--kind NARROW"] if _round_kind(t) == "narrow" else []
    line = _merge_call(t, "--round", f"r{t.n}", "--head", q(t.task_head), *kind)
    return ("RUN merge-findings", [line, *_after_pr(t), _ref(t, "review.md", "3.10.4")], f"run it, {MERGE_THEN}",
            f"every reviewer of round {t.n} replied and there is no findings file")


def set_aside(t):
    found = _current(t)
    unruled = [x for x in found["set_aside"] if not x["ruling"]] if found else []
    if not unruled:
        return None
    path = f"{t.dir}/{one(found['file'])}"
    do = [f"no ruling: {one(x['line'])}" for x in unruled]
    do.append(f"append to each such line of {path} §5 'Ruling: KEEP' or 'Ruling: UNDO, <the fix>', by the test of "
              f"{t.facts['skill']}/references/review.md (3.10.4 Set aside), before anything else is routed")
    return "JUDGE set-aside", do, "write the ruling into the findings file, then ask again", \
        "a Set aside line has no ruling"


def to_lane_m(t):
    found = _current(t)
    if not t.state.get("fast") or t.state.get("keep_lane") or not found:
        return None
    reasons = []
    if found["high"]:
        reasons.append("a HIGH finding is confirmed")
    if found["round"] > 1 and _blockers(t, found):
        reasons.append("a finding still blocks after one fix")
    return tempo_say.to_lane_m(t.state, t.facts, reasons) if reasons else None


def _reading_open(t):
    """The findings whose READING question is neither judged nor settled."""
    found = _current(t)
    if not found or hard_stop(t) or not found["reading"] or t.judged(f"reading:r{t.n}"):
        return None
    return found


def _reading_answer(t):
    since = _bump(t)["position"]
    return _answered(t, "OUT-OF-ORDER-DECISION", since) or _answered(t, "BEHAVIOUR-CHANGE", since)


def ask_reading(t):
    if not _reading_open(t) or _reading_answer(t):
        return None
    kind = "BEHAVIOUR-CHANGE" if t.state.get("flow") == "BUG" else "OUT-OF-ORDER-DECISION"
    words = ["when the request, the ticket and its sources show which reading Jorge meant, ask nothing: record "
             f"{_judge(t, f'reading:r{t.n}')} (plan: the other reading is the one he meant)",
             f"else only Jorge can say: {_ref(t, 'review.md', '3.10.5.2.2')}"]
    return raise_stop(t.state, t.facts, "reading", kind, words, "a blocking READING finding has no answer",
                      recommended=False)


def judge_reading(t):
    if not _reading_open(t) or not _reading_answer(t):
        return None
    do = ["read the answer. plan: the criteria are re-derived from the request. keep: the diff's reading ships, as a "
          "pr.md §2 assumption"]
    return "JUDGE reading", do, _judge(t, f"reading:r{t.n}"), "the READING question is answered and not recorded"


def _fix_chain(t):
    found = _current(t)
    if not found or hard_stop(t) or not found["introduced"] or not _blockers(t, found):
        return None
    return found


def ask_fix_chain(t):
    since = _bump(t)["position"]
    if not _fix_chain(t) or _answered(t, "FIX-CHAIN", since) or _judged_since(t, f"fix-chain:r{t.n}", since):
        return None
    return raise_stop(t.state, t.facts, "fix-chain", "FIX-CHAIN",
                [f"no second patch: the last fix introduced a blocking finding; {_ref(t, 'review.md', '3.10.5.1')}"],
                f"round {t.n} holds a blocking finding the last fix introduced")


def judge_fix_chain(t):
    answer = _answered(t, "FIX-CHAIN", _bump(t)["position"])
    code = f"fix-chain:r{t.n}"
    if not _fix_chain(t) or not answer or _judged_since(t, code, answer["position"]):
        return None
    do = ["read the answer. plan: back to the plan for that area. cut: its change leaves the PR. ship: as known risks, "
          "never with a HIGH open"]
    return "JUDGE fix-chain", do, _judge(t, code), "FIX-CHAIN is answered and which way is not recorded"


def _fail_line(t, artifact):
    return _state(t, "log", "REVIEW", q(artifact), "FAIL", "--to BUILD")


def review_fail(t):
    if hard_stop(t):
        return None
    bump, n = _bump(t), t.n
    code = f"loop-limit:r{n}"
    if bump["refused"] == 1:
        if t.judged(code) != "plan" or not _judged_since(t, code, bump["position"]) \
                or any(p > bump["position"] for p in _logs(t, "REVIEW", to="BUILD")):
            return None
        artifact = t.facts["findings"].get("file") or f"findings-r{n - 1}.md"
        do = ["LOOP-LIMIT was answered with a re-spec: BUILD's fix round amends the plan first"]
        return ("RUN review-fail", do, _fail_line(t, artifact), "the answer to LOOP-LIMIT goes back to the plan")
    found = _current(t)
    if not found or not _blockers(t, found):
        return None
    do = []
    chain = t.judged(f"fix-chain:r{n}")
    if chain in ("plan", "cut"):
        do.append("the architect re-specs the area of the fix chain" if chain == "plan" else
                  "cut that area's change from the PR and name each criterion it serves as not built")
    do.append(_ref(t, "review.md", "3.10.5"))
    return ("RUN review-fail", do, _fail_line(t, found["file"]),
            f"round {n} holds a blocking finding or a ruling that is UNDO")


def extra_round(t):
    """The NARROW round outside the counter for the code no round saw, at the Hard stop (3.10.6.2, 3.10.6.4)."""
    if not hard_stop(t) or not t.value("review", "unreviewed"):
        return None
    extra = t.facts["extra"]
    tag = f"qa{t.value('extra', 'round')}"
    raw = t.value("extra", "raw")
    sensitive = known(t.value("review", "sensitive").get("full"), "review.sensitive.full")
    lenses = ["correctness", *(["security"] if sensitive else [])]
    qa_fails, passed_to_qa = _logs(t, "QA"), _logs(t, "REVIEW", to="QA")
    failed = [x["position"] for x in t.facts["log"] if x["stage"] == "QA" and x["result"] == "FAIL"]
    after_qa = bool(qa_fails and failed and max(failed) > max(passed_to_qa, default=-1))
    if after_qa:
        known(t.facts.get("qa") or None, "qa")
        previous, fixes = t.value("qa", "head"), t.value("qa", "file")
    else:
        previous, fixes = t.value("findings", "head"), t.value("findings", "file")
    missing = [x for x in lenses if f"{x}-{tag}.md" not in raw]
    if missing:
        missing = _missing(t, missing, raw, tag)
        if not missing:
            return None
        return _reviewers(t, "AGENT extra-review", missing, tag, "NARROW", previous, previous, fixes,
                          "no review round saw code of the task branch, past the hard stop")
    if known(extra.get("open"), "extra.open"):
        return _high_check(t, tag, "a HIGH candidate of the extra round has no second look")
    more = [] if after_qa else ["--fixes", q(fixes)]
    line = _merge_call(t, "--round", tag, "--prev-head", q(previous), "--head", q(t.task_head), *more)
    do = [line, "it opens no fix: its confirmed findings are known risks", _ref(t, "review.md", "3.10.6")]
    return "RUN merge-extra", do, f"run it, {MERGE_THEN}", "the extra round has its raw files and no findings file"


def _risks(t):
    """[(judgement code, findings file)] of the known risks that are not recorded."""
    out = []
    found, extra = t.facts["findings"], t.facts["extra"]
    if found and (found["blocking"] or found["high"] or _undone(found)):
        out.append((f"known-risks:r{found['round']}", found["file"]))
    name = extra.get("file")
    if name:
        number = name.rpartition("-")[2].partition(".")[0]
        out.append((f"known-risks:qa{number}", name))
    return [(code, name) for code, name in out if t.judged(code) is None]


def known_risks(t):
    if not hard_stop(t):
        return None
    owed = _risks(t)
    if not owed:
        return None
    do = [f"record each confirmed finding and UNDO ruling of {t.dir}/{one(name)} as a known risk (rule on its SET "
          "ASIDE lines first)" for _, name in owed]
    do.append("a HIGH known risk ships only on Jorge's word: it is asked at ASK gate-pr, before the PR opens")
    do.append(_ref(t, "review.md", "3.10.6.1"))
    then = "; ".join(_judge(t, code) for code, _ in owed)
    return "RUN known-risks", do, then, "review is at its hard stop and what is open is not recorded"


def review_pass(t):
    found = _current(t)
    hard = hard_stop(t)
    if not hard and (not found or _blockers(t, found) or any(not x["ruling"] for x in found["set_aside"])):
        return None
    found = found or t.facts["findings"]
    artifact = found.get("file") or "<the newest findings file>"
    result = "FAIL" if hard or found.get("result") == "FAIL" else "PASS"
    do = []
    if hard and _held(t):
        do.append(f"first drop the held count: {_state(t, 'set', '--review-hold off')}")
    do.append("refused with MISSING: or UNREVIEWED: log the round without --to, "
              f"{_state(t, 'log', 'REVIEW', q(artifact), result)}, then ask again, and the round it names is counted; "
              f"for a MISSING: lens, which needs a FULL round, record {_judge(t, f'round-kind:{t.n + 1}', ('full',))} first")
    do.append(_ref(t, "review.md", "3.10"))
    if t.value("review", "depth") == "SLICE":
        then = f"{_state(t, 'log', 'REVIEW', q(artifact), result)}, then {_state(t, 'set', '--stage DONE')}"
        return "RUN review-pass", do, then, "the review of this slice is done, and a slice has no QA"
    if t.value("ship", "docs_update"):
        do.append(f"the docs sweep belongs to this review: {_ref(t, 'qa.md', '3.11 Docs sweep')}")
    why = "review is at its hard stop" if hard else f"review round {t.n} passes"
    return "RUN review-pass", do, _state(t, "log", "REVIEW", q(artifact), result, "--to QA"), why


# ---------- QA ----------

def _accepted(t):
    """Whether Jorge accepted check 3 for the report of this QA round, at the tree of the task branch head."""
    report = t.facts["qa"]
    return bool(report) and report.get("round") == _qa_round(t) and known(report.get("accepted"), "qa.accepted")


def _qa_round(t):
    """The QA round the task is in: the one after the last logged, or that one itself while its PASS was logged without
    the next stage and still holds (#431): the audit and the way to SHIP are then still owed, no new round."""
    n = (t.state.get("counters") or {}).get("qa", 0)
    report, last = t.facts.get("qa"), (t.facts.get("log") or [None])[-1]
    if not (n and report and last and t.state.get("stage") == "QA" and report.get("round") == n):
        return n + 1
    if (last["stage"], last["result"], last["to"] or "", _leaf(last["artifact"])) != ("QA", "PASS", "", report["file"]):
        return n + 1
    return n if known(report.get("accepted"), "qa.accepted") or known(report.get("holds"), "qa.holds") else n + 1


def _report(t):
    """The report of this QA round that holds for the task branch, else None. An accepted one counts as PASS, whatever its
    lines, its Result or its head say: `said` keeps the Result it holds."""
    report = t.facts["qa"]
    if not report or report.get("round") != _qa_round(t):
        return None
    if _accepted(t):
        return {**report, "result": "PASS", "said": report["result"], "failed": [], "blocked": []}
    return report if known(report.get("holds"), "qa.holds") else None


def _since(t):
    """The position the report of this round is compared at: that of the run that wrote it, else (the script's report)
    that of the newest event before it was written."""
    position = known(t.facts["qa"].get("position"), "qa.position")
    return position if position >= 0 else known(t.facts["qa"].get("written"), "qa.written")


def _blocked(report):
    """The BLOCKED lines. A Done-when step is BLOCKED because its criteria are: theirs is the kind that counts."""
    lines = report["blocked"]
    if any(x["tag"].startswith("AC-") for x in lines):
        lines = [x for x in lines if not (x["tag"].startswith("DW-") and x["kind"] == "ENVIRONMENT")]
    return lines


def _way_out(t, report):
    """The tags the QA agent has to do over in the report of this round."""
    since = _since(t)
    source, architect = _answered(t, "MISSING-SOURCE", since), t.architect_after(since)
    return [x["tag"] for x in _blocked(report) if x["kind"] == "LEFT"
            or (source and x["kind"] in SOURCE_KINDS) or (architect and x["kind"] == "KNOWN-LIMIT")]


def _failed(report):
    """A failed tag, or a FAIL that no line holds: a BLOCKED line alone makes the report read FAIL too."""
    return bool(report["failed"]) or (report["result"] == "FAIL" and not report["blocked"])


def _passing(t):
    report = _report(t)
    if report and report["result"] == "PASS" and not report["failed"] and not report["blocked"]:
        return report
    return None


def _criteria_line(t):
    tree = t.int_tree()
    words = [_script(t, "tempo_run.py"), "--task", q(t.dir), "--in", q(tree), "--label criteria", "--",
             _script(t, "tempo_criteria.py"), q(t.dir), "--repo", q(t.repo), "--worktree", q(tree), "--head",
             q(t.task_head), "--out", f"qa-r{t.m}.md"]
    return cmd(" ".join(words))


def _qa_prompt(t, only=(), over=False, sensitive="<the SENSITIVE: lines of the task's diff, or NIL>"):
    """The prompt call of the QA agent; `only`: the tags it does over in the report that is there, `over`: it works
    over that report."""
    logged = bool(_logs(t, "QA"))
    files = t.facts["files"]
    fields = [("head", t.task_head), ("integration worktree", t.int_tree()), ("task branch", t.branch_name),
              ("criteria source", _criteria_source(t)),
              ("integrated runs", "<ID and TREE: of each run, from integration.md>"),
              ("surfaces", "<the output of <cfg> qa --paths on the diff, and of <cfg> qa, or NIL>"),
              ("Done-when", "<the DW-n steps of the Task Card and the map of spec.md §1 or wo-01.md §2, or NIL>"),
              ("SLOW lines", "<the SLOW: lines of <cfg> bars, or NIL>"),
              ("SENSITIVE lines", sensitive),
              ("progress file", f"{t.dir}/qa/progress.md")]
    if logged:
        fields.append(("retest tags", "<the AC tags the fixes since the last logged QA touch>"))
    if only:
        fields.append(("only tags", ", ".join(one(x) for x in only)))
    inputs = _inputs(t, "task.md", "spec.md", "repro.md", "integration.md")
    if _criteria_source(t) == "wo-01.md §2":
        inputs += _inputs(t, "wo-01.md")
    if (only or over) and f"qa-r{t.m}.md" in files:
        inputs.append(f"qa-r{t.m}.md")
    return t.prompt("qa", "qa", f"qa-r{t.m}.md", inputs=inputs, fields=fields)


def _deliveries(t):
    return sum(t.judged(f"docs-deliver:r{t.m}.{i}") is not None for i in (1, 2))


def _upkeep(t):
    """Whether this task has a docs delivery."""
    return not t.state.get("fast") and t.value("ship", "docs_update")


def _status_code(t):
    """The judgement of the docs status that is owed for the task head, "" after the second delivery."""
    k = _deliveries(t)
    return f"docs-status:r{t.m}.{k + 1}@{t.task_head[:7]}" if k < 2 else ""


def _pending(t):
    return sorted(name for name, applied in t.facts["docs_checks"].items() if not applied)


def _older(t, code):
    """The unapplied check files whose docs check started before the status `code` was judged."""
    return [x for x in _pending(t) if t.runs(x) and max(r["position"] for r in t.runs(x)) < t.judged_at(code)]


def _check_owed(t):
    """The status of this head marks a doc and no docs check ran for it. A file that waits from before it blocks none."""
    if not _upkeep(t):
        return False
    code = _status_code(t)
    if not code or t.judged(code) != "owed" or _flying(t, r"docs-delivery-\d+-\d+\.md"):
        return False
    checked = any(r["position"] > t.judged_at(code) for r in t.facts["runs"]
                  if re.fullmatch(r"docs-delivery-\d+-\d+\.md", _leaf(r.get("output"))))
    return not checked and len(_older(t, code)) == len(_pending(t))


def _check_lines(t):
    """(do lines, labels) of the docs checks of the next delivery round."""
    n = 1 + max((int(m.group(1)) for x in t.facts["docs_checks"]
                 if (m := re.fullmatch(r"docs-delivery-(\d+)-\d+\.md", x))), default=0)
    label = f"reviewer-docs-{n}-<k>"
    line = t.prompt("reviewer", label, f"review/docs-delivery-{n}-<k>.md",
                    fields=[("lens", "DOCS-DELIVERY"), ("base", t.base()), ("head", t.task_head),
                            ("integration worktree", t.int_tree()), ("doc", "<the doc's path>"),
                            ("read at", "<the path to read it at>"), ("stale paths", "<its stale paths, or NIL>"),
                            ("sweep findings", "<the DOCS findings that name it, or NIL>")])
    do = [f"one docs check for each TASK doc of the status and each doc of a sweep finding, at most 8 at once: {line}",
          _ref(t, "qa.md", "3.11 Docs delivery")]
    code = _status_code(t)
    older = _older(t, code)
    if older:
        void = f"{t.dir}/void/{t.task_head[:7]}"
        paths = " ".join(q(f"{t.dir}/review/{x}") for x in older)
        do.append(f"older check files wait: {', '.join(older)}. One still holds for a doc whose stale paths no fix touched "
                  f"since: check no such doc again. Move each other one aside before its new check: "
                  f"{cmd(f'mkdir -p {q(void)}')}, then {cmd(f'mv <those of {paths}> {q(void)}/')}; when every marked doc "
                  f"has a file that holds, start none and record {_judge(t, code, ('none',))}")
    return do, [label]


def criteria(t):
    if _report(t) or t.flight(f"qa-r{t.m}.md"):
        return None
    none = known(t.facts["criteria"].get("none"), "criteria.none")
    if not (t.state.get("fast") or none):
        return None
    do = [_int_tree_line(t), _criteria_line(t),
          "on exit 0 with a SENSITIVE: DELETE or SENSITIVE: MIGRATION change, the next answer is the QA agent's, so that "
          "path runs twice, on copies", _ref(t, "qa.md", "3.11 Criteria a command proves")]
    then = "ask again. Exit 2: correct what it names first; never write a result into the report yourself"
    return "RUN criteria", do, then, "the criteria a command proves have no report on this head"


def docs_status(t):
    if not _upkeep(t):
        return None
    code = _status_code(t)
    if not code or t.judged(code) is not None:
        return None
    local = t.value("ship", "docs_local")
    words = [tempo_say.script(t.facts, "../../docs/scripts/tempo_docs.py"), "status", "--repo", q(t.int_tree()),
             "--home", q(t.value("ship", "docs_home")), "--since", q(t.base())]
    words += ["--task-dir", q(t.dir)] if local else []
    do = [_int_tree_line(t), f"{cmd(' '.join(words))} (add --adr for each ADR folder of the docs line)",
          "owed: a line ends with TASK, or a sweep finding has a doc; none: neither",
          _ref(t, "qa.md", "3.11 Docs delivery")]
    then = _judge(t, code)
    if not _deliveries(t) and not _report(t) and not _flying(t, r"qa-r\d+\.md"):
        do.append(f"QA starts at once, beside this: {_qa_prompt(t)}")
        then += f"; start the QA agent, then {t.started('qa')}"
    return "RUN docs-status", do, then, "the docs status of this head is not judged"


def qa_agent(t):
    if t.flight(f"qa-r{t.m}.md"):
        return None
    report = _report(t)
    only = _way_out(t, report) if report else []
    if report and not only:
        return None
    do = [_int_tree_line(t), _qa_prompt(t, only), _ref(t, "qa.md", "3.11 Call qa")]
    labels = ["qa"]
    if _check_owed(t):
        lines, more = _check_lines(t)
        do, labels = [*do, *lines], [*labels, *more]
    why = f"the QA agent has {', '.join(only)} to do" if only else f"QA round {t.m} has no report on this head"
    return "AGENT qa", do, f"start it, then {t.started(*labels)}", why


def sensitive_qa(t):
    """A script report passes a path that deletes or migrates data: the QA agent runs it twice, on copies (qa 2.6.2)."""
    report = _passing(t)
    if not report or _accepted(t) or known(report.get("position"), "qa.position") >= 0:  # a QA run wrote the report
        return None
    known(t.facts.get("review") or None, "review")
    found = known(t.value("review", "sensitive").get("full"), "review.sensitive.full")
    if not (found.startswith("unknown") or any(x.startswith(("DELETE ", "MIGRATION ")) for x in found.split(", "))):
        return None
    do = [_int_tree_line(t), _sensitive(t, t.base()), _qa_prompt(t, over=True, sensitive=found),
          _ref(t, "qa.md", "3.11 Sensitive changes")]
    return ("AGENT qa", do, f"start it, then {t.started('qa')}",
            "the script passed a change that deletes or migrates data, and no QA agent wrote on its report")


def ask_missing_source(t):
    report = _report(t)
    if not report or report["failed"]:
        return None
    tags = [x["tag"] for x in _blocked(report) if x["kind"] in SOURCE_KINDS]
    if not tags or _answered(t, "MISSING-SOURCE", _since(t)):
        return None
    words = [f"never send it to BUILD: give what QA tried for {', '.join(one(x) for x in tags)}, from "
             f"{t.dir}/{one(report['file'])}", _ref(t, "qa.md", "3.11 Kinds of not-PASS")]
    return raise_stop(t.state, t.facts, "missing-source", "MISSING-SOURCE", words,
                      "a criterion is BLOCKED on what only Jorge can give")


def known_limit(t):
    report = _report(t)
    if not report or report["failed"]:
        return None
    tags = [x["tag"] for x in _blocked(report) if x["kind"] == "KNOWN-LIMIT"]
    if not tags or t.architect_after(_since(t)) or t.labelled("architect"):
        return None
    known(t.keys or None, "orders")
    do = [t.architect([one(report["file"])], t.keys),
          f"rewrite {', '.join(one(x) for x in tags)} as Live: NONE (external: ...) with the test that asserts it; a "
          "missing test goes to the builder of the order", _ref(t, "qa.md", "3.11 Kinds of not-PASS")]
    return "AGENT known-limit", do, f"start it, then {t.started('architect')}", "a criterion is a KNOWN-LIMIT"


def _at_limit(t):
    """The report of a FAIL at the QA limit, else None."""
    report = _report(t)
    limit = t.counters.get("qa_limit")
    return report if report and _failed(report) and limit and t.m >= limit else None


def ask_qa_limit(t):
    if not _at_limit(t):
        return None
    since = _since(t)
    if _answered(t, "LOOP-LIMIT", since) or _judged_since(t, f"loop-limit:qa{t.m}", since):
        return None
    return raise_stop(t.state, t.facts, "loop-limit", "LOOP-LIMIT", [_ref(t, "qa.md", "3.11")],
                f"QA round {t.m} failed at the limit of {t.counters.get('qa_limit')} rounds")


def judge_qa_limit(t):
    if not _at_limit(t):
        return None
    answer = _answered(t, "LOOP-LIMIT", _since(t))
    code = f"loop-limit:qa{t.m}"
    if not answer or (_judged_since(t, code, answer["position"]) and t.judged(code) in ("round", "drop")):
        return None
    do = ["read the answer in its esc file. round: one more fix round. drop: the criterion leaves the scope"]
    return ("JUDGE loop-limit", do, _judge(t, code, ("round", "drop")),
            "LOOP-LIMIT is answered and which way is not recorded")


def drop_criterion(t):
    report = _at_limit(t)
    if not report or t.judged(f"loop-limit:qa{t.m}") != "drop" \
            or not _judged_since(t, f"loop-limit:qa{t.m}", _since(t)):
        return None
    void = f"{t.dir}/void/{t.task_head[:7]}"
    path = f"{t.dir}/{one(report['file'])}"
    do = ["mark each dropped criterion in every document that holds it, as '[AC-n] DROPPED (esc-N.md, <date>). Was: "
          "...'",
          f"the report judged the old criteria: {cmd(f'mkdir -p {q(void)}')}, then "
          f"{cmd(f'mv {q(path)} {q(void)}/')}", _ref(t, "qa.md", "3.11")]
    return "RUN drop-criterion", do, "then ask again: QA runs on what is left", "Jorge dropped a criterion"


def qa_fail(t):
    report = _report(t)
    if not report or not _failed(report):
        return None
    code = f"loop-limit:qa{t.m}"
    if _at_limit(t) and not (t.judged(code) == "round" and _judged_since(t, code, _since(t))):
        return None
    do = ["apply no docs check; the failing criteria and their evidence go back to BUILD", _ref(t, "qa.md", "3.11")]
    return ("RUN qa-fail", do, _state(t, "log", "QA", q(report["file"]), "FAIL", "--to BUILD"),
            f"QA round {t.m} failed")


def _audited(t, code):
    """(the judgement of the audit, the head it checks)."""
    if code == "audit" and not _accepted(t):
        head = known(t.facts["qa"].get("head") or None, "qa.head")
    else:
        head = t.task_head
    return f"{code}:{head[:7]}", head


def audit(t, code):
    """The step that runs the audit `code`, None when none is owed now."""
    subject, head = _audited(t, code)
    choice = t.judged(subject)
    if choice in ("pass", "accepted", "high", "stop"):
        at = t.judged_at(subject)
        gate, asked = _answered(t, "GATE-PR", at), _answered(t, "AUDIT", at)
        if choice == "high":
            ruled = f"gate-pr:r{_count(t)}"
            gate = gate and t.judged(ruled) == "ship" and _judged_since(t, ruled, gate["position"])
        if not (gate or asked):
            return None
    limits, ship = t.facts["limits"], t.facts["ship"]
    order_check = known(limits.get("order_check"), "limits.order_check")
    flags = ["--order-check"] if order_check else []
    words = [_script(t, "tempo_audit.py"), q(t.dir), "--head", q(head), "--base", q(t.base()), "--repo", q(t.repo),
             "--cfg", q(t.cfg), *flags]
    words += [] if known(ship.get("docs_update"), "ship.docs_update") else ["--docs-update off"]
    words += ["--docs-local"] if known(ship.get("docs_local"), "ship.docs_local") else []
    where = ("qa.md", "3.11 Audit after QA") if code == "audit" else ("ship.md", "3.12 Audit")
    do = [_state(t, "reviews", "--head", q(head), "--record", *flags), cmd(" ".join(words)),
          "pass: AUDIT: PASS. fix: it names what TEMPO corrects itself; correct it, record fix, and the audit runs "
          "again. high: a HIGH risk needs Jorge's word. stop: any other mismatch",
          "accepted: AUDIT: FAIL with AUTOPILOT: ACCEPT-6; record the accept first", _ref(t, *where)]
    return "RUN audit", do, _judge(t, subject), f"the head {head[:7]} has no audit that stands"


AUDIT_NEXT = {
    "audit": "AUDIT answered -> (a) the step each MISMATCH names, then the audit again / (b) record the accepts, then "
             "SHIP",
    "ship-audit": "SHIP: (a) the step each MISMATCH names, then the audit again; (b) record the accepts, then open the "
                  "PR",
}


def gate_round(t):
    """The one more round Jorge gave at GATE-PR. Its log names the file that holds the HIGH risk."""
    extra = known(t.facts.get("extra"), "extra")
    high = known(extra.get("high_files"), "extra.high_files")
    artifact = high[-1] if high else known((t.facts.get("findings") or {}).get("file"), "findings.file")
    limit = max((t.state.get("counters") or {}).get("review_limit") or 0, _count(t) + 1)  # never lowered
    then = f"{_state(t, 'set', f'--review-limit {limit}')}, then {_fail_line(t, artifact)}"
    return "RUN gate-round", [_ref(t, "review.md", "3.10.6.3")], then, "Jorge gave one more round for the HIGH risk"


def ask_audit(t, code):
    """The question, the judgement or the way on of an audit that is `high` or `stop`, None for any other."""
    subject, head = _audited(t, code)
    choice = t.judged(subject)
    if choice not in ("high", "stop"):
        return None
    at = t.judged_at(subject)
    if choice == "stop":
        if _answered(t, "AUDIT", at):
            return None
        words = ["open or edit no PR", _state(t, "set", "--next", q(AUDIT_NEXT[code])),
                 _ref(t, "ship.md", "3.12 Audit")]
        return raise_stop(t.state, t.facts, "audit", "AUDIT", words, f"the audit of {head[:7]} stops")
    answer = _answered(t, "GATE-PR", at)
    if not answer:
        next_ = "SHIP: HIGH risk answered -> (a) open the PR / (b) one more round"
        words = ["give the finding, what goes wrong in use, and the options: (a) open the PR with the risk named, (b) "
                 "one more round, (c) stop with the branch kept", _state(t, "set", "--next", q(next_)),
                 _ref(t, "review.md", "3.10.6.1.1")]
        return raise_stop(t.state, t.facts, "gate-pr", "GATE-PR", words, f"the audit of {head[:7]} holds a HIGH risk")
    n = _count(t)
    ruled = f"gate-pr:r{n}"
    if not _judged_since(t, ruled, answer["position"]):
        do = ["read the answer. ship: the PR opens with the risk named. round: one more review round fixes it. stop: "
              "the run ends, the branch is kept"]
        return "JUDGE gate-pr", do, _judge(t, ruled), "GATE-PR is answered and which way is not recorded"
    if t.judged(ruled) == "round":
        return gate_round(t)
    if t.judged(ruled) == "stop":
        do = ["tell Jorge in one line that the run ends and the branch is kept", _ref(t, "review.md", "3.10.6.1.1")]
        then = _state(t, "set", "--status ABORTED", "--next", q("Jorge stopped at GATE-PR: the branch is kept"))
        return "RUN gate-stop", do, then, "Jorge stopped the run at GATE-PR"
    return None


def qa_audit(t):
    return audit(t, "audit") if _passing(t) else None


def qa_ask_audit(t):
    return ask_audit(t, "audit") if _passing(t) else None


def docs_deliver(t):
    pending = _pending(t)
    if not _passing(t) or not _upkeep(t) or _deliveries(t) >= 2 or not pending:
        return None
    local = t.value("ship", "docs_local")
    round_ = _deliveries(t) + 1
    words = [tempo_say.script(t.facts, "../../docs/scripts/tempo_docs.py"), "deliver", "--repo", q(t.int_tree()),
             "--home", q(t.value("ship", "docs_home"))]
    words += [f"--apply {q(f'{t.dir}/review/{x}')}" for x in pending]
    words += ["--bars", q(f"{t.cfg} bars --repo {q(t.repo)}"), "--message", '"<a docs commit message>"']
    words += ["--task-dir", q(t.dir)] if local else []
    do = [_int_tree_line(t), f"{cmd(' '.join(words))} (add --adr for each ADR folder of the docs line, and "
          "--ack-message and --commit-arg by the commit rules)",
          "a TASK doc with no check file: start its check first",
          "ok: DELIVER: OK with no FALLBACK. fallback: a FALLBACK line. failed: an ERROR twice",
          _ref(t, "qa.md", "3.11 Docs delivery")]
    return ("RUN docs-deliver", do, _judge(t, f"docs-deliver:r{t.m}.{round_}"),
            "docs checks are written and not applied")


def docs_check(t):
    if not _passing(t) or not _check_owed(t):
        return None
    do, labels = _check_lines(t)
    return "AGENT docs-check", do, f"start them in one message, then {t.started(*labels)}", "a doc owes its check"


def docs_fix(t):
    report = _passing(t)
    if not report or t.judged(f"docs-fix:r{t.m}") is not None or not t.value("ship", "docs_update"):
        return None
    fallback = any(t.judged(f"docs-deliver:r{t.m}.{i}") in ("fallback", "failed") for i in (1, 2))
    if not fallback and not report["notes"]:
        return None
    known(t.keys or None, "orders")
    key = t.keys[0]
    nn = key.rpartition("-")[2]
    do = [f"QA note: {one(x)}" for x in report["notes"]]
    do += ["a FALLBACK doc: one doc-only fix for it"] if fallback else []
    do.append("one doc-only fix, to the builder of the order that owns the doc, else the lowest one: " + t.prompt(
        "builder", f"builder-{nn}", f"report-{nn}.md", "FIX", [f"wo-{nn}.md", one(report["file"])],
        [("worktree", t.worktree(key)), ("branch", t.stored(key).get("branch") or "<branch>"),
         ("fold fixes", "<git.fold_fixes>"), ("PR open", "yes" if t.state.get("pr") or t.state.get("prs") else "no")]))
    do.append("integrate it (BARS: NONE keeps the QA pass); when it is committed already, only integrate and record")
    do.append(_ref(t, "qa.md", "3.11 QA docs notes"))
    then = f"{t.started(f'builder-{nn}')}; once its fix is integrated, {_judge(t, f'docs-fix:r{t.m}')} (left: BLOCKED)"
    return "AGENT docs-fix", do, then, "a doc is left to fix"


def qa_pass(t):
    report = _passing(t)
    if not report:
        return None
    subject, _ = _audited(t, "audit")
    if t.judged(subject) not in ("pass", "accepted"):
        return None
    do = ["refused: it names what is missing", _ref(t, "qa.md", "3.11")]
    return ("RUN qa-pass", do, _state(t, "log", "QA", q(report["file"]), report.get("said", "PASS"), "--to SHIP"),
            f"QA round {t.m} passed and its audit stands")


# ---------- beside a running agent ----------

def _voiding(t):
    """The findings of the round that void its QA: they block or hold an UNDO, before the Hard stop. None for any other."""
    found = _current(t)
    if not found or hard_stop(t) or not _blockers(t, found):
        return None
    logs = [x for x in t.facts["log"] if x["stage"] == "REVIEW" and _leaf(x["artifact"]) == found["file"]]
    # FAIL --to QA with no `reading` judged: the hard stop of an older TEMPO, whose open findings are known risks
    older = logs and logs[-1]["result"] == "FAIL" and logs[-1]["to"] == "QA" and not t.judged(f"reading:r{_count(t)}")
    return None if older else found


def qa_review_fail(t):
    found = _voiding(t)
    if not found:
        return None
    return ("RUN review-fail", ["no QA on this head: the round goes back to BUILD", _ref(t, "review.md", "3.10.5")],
            _fail_line(t, found["file"]), "a finding of the review blocks, or a ruling is UNDO")


def stop_qa(t):
    """A round that failed, or a ruling that is UNDO, voids the QA and the docs checks that run (3.11)."""
    running = _flying(t, CHECKS)
    if not running or not _voiding(t):
        return None
    head = t.task_head[:7]
    void, tree = f"{t.dir}/void/{head}", f"{t.root}/{t.id}-qa"
    run = f"{_script(t, 'tempo_run.py')} --task {q(t.dir)}"
    kept = f"{t.dir}/qa/r{t.m - 1}"
    do = [f"TaskStop each of {', '.join(running)}; wait for no reply",
          f"{cmd(f'{run} status')}, then {cmd(f'{run} stop <ID>')} for each run QA started, never the integrate's",
          _state(t, "agent", "done", *(q(x) for x in running)),
          cmd(f"{_script(t, 'tempo_procs.py')} teardown --task {q(t.dir)} --services-only"),
          f"when the worktree {tree} is there: {cmd(f'{t.cfg} teardown --worktree {q(tree)}')} and run the lines it "
          f"prints, then {_git(t, 'worktree remove', q(tree))}",
          cmd(f"mkdir -p {q(void)}"),
          f"move what the stopped QA saved, those that exist: {cmd(f'mv {q(t.dir)}/qa/AC-* {q(void)}/')}, "
          f"{cmd(f'mv {q(t.dir)}/qa/design {q(t.dir)}/qa/progress.md {q(void)}/')}"
          + (f", and a qa-r{t.m}.md you did not log" if f"qa-r{t.m}.md" in t.facts["files"] else "")]
    if _logs(t, "QA"):
        do.append(f"a retest, and {kept}/ is not there: move qa/AC-* and qa/design to {kept}/ instead")
    do.append(_ref(t, "qa.md", "3.11 Stop a void QA"))
    return ("RUN stop-qa", do, "ask again: the round is routed once they are stopped",
            "the review failed this head while a QA or docs check runs on it")


def _review_beside(t):
    return stop_qa(t) or reviewers(t)


def _qa_beside(t):
    answer = stop_qa(t)
    if answer or not _flying(t, r"qa-r\d+\.md"):
        return answer
    return docs_status(t) or _check_beside(t)


def _check_beside(t):
    if not _check_owed(t):
        return None
    do, labels = _check_lines(t)
    return "AGENT docs-check", do, f"start them in one message, then {t.started(*labels)}", "a doc owes its check"


# ---------- the stages ----------

REVIEW_STEPS = (count_round, ask_loop_limit, judge_loop_limit, judge_round_kind, reviewers, high_check, merge_findings,
                set_aside, to_lane_m, ask_reading, judge_reading, ask_fix_chain, judge_fix_chain, review_fail,
                extra_round, known_risks, review_pass)
QA_STEPS = (qa_review_fail, criteria, docs_status, qa_agent, sensitive_qa, ask_missing_source, known_limit, ask_qa_limit, judge_qa_limit,
            drop_criterion, qa_fail, qa_audit, qa_ask_audit, docs_check, docs_deliver, docs_fix, qa_pass)


def _absent(stage, facts):
    return [name for name in NEEDS[stage] if facts.get(name) is None]


def _decide(stage, state, facts, steps):
    missing = _absent(stage, facts)
    if missing:
        return tempo_say.unplaced(state, facts, missing)
    try:
        t = Stage(state, facts)
        for step in steps:
            answer = step(t)
            if answer:
                return answer
    except Unknown as e:
        return tempo_say.unplaced(state, facts, [flat(x) for x in e.args])
    return tempo_say.unplaced(state, facts, ["findings"])


def _beside(stage, state, facts, run):
    if _absent(stage, facts):
        return None
    try:
        return run(Stage(state, facts))
    except Unknown:
        return None


def review(state, facts):
    return _decide("REVIEW", state, facts, REVIEW_STEPS)


def qa(state, facts):
    return _decide("QA", state, facts, QA_STEPS)


def beside_review(state, facts):
    return _beside("REVIEW", state, facts, _review_beside)


def beside_qa(state, facts):
    return _beside("QA", state, facts, _qa_beside)


STAGES = {"REVIEW": review, "QA": qa}
BESIDE = {"REVIEW": beside_review, "QA": beside_qa}


# ---------- the ledger ----------

def _checks(function, *rows):
    return rules("CHECK", f"tempo_flow_review.{function}", rows)


def _prints(function, *rows):
    return rules("PRINT", f"tempo_flow_review.{function}", rows)


def _judges(function, *rows):
    return rules("JUDGE", f"tempo_flow_review.{function}", rows)


RULES = {
    **_checks("count_round", ("3.10.1", "count the round before the reviewers start; HELD and REUSED take it")),
    **_checks("ask_loop_limit", ("3.10.2", "past the limit, raise LOOP-LIMIT before reviewing")),
    **_judges("judge_loop_limit", ("3.10.2 Answer", "which way the LOOP-LIMIT answer went is recorded")),
    **_checks("_round_kind", ("3.10.3", "round 1 is FULL, a later one NARROW on a small fix")),
    **_checks("_round_kind", ("3.10.3.1", "a NARROW fix diff is within narrow_fix_lines"),
              ("3.10.3.3", "a round after a FIX-CHAIN re-spec is FULL")),
    **_judges("judge_round_kind", ("3.10.3.2", "a NARROW round follows no changed criterion that was approved")),
    **_checks("reviewers", ("3.10.4", "one reviewer per owed lens, together")),
    **_prints("_reviewers", ("3.10.4 Sensitive", "the sensitive command runs before the round"),
              ("3.10.4 Empty diff", "an empty diff is never reviewed"),
              ("3.10.4 Replies", "a reviewer that read nothing is started once more"),
              ("3.10.4 Model", "a small S or M diff gets the cheaper model")),
    **_prints("_reviewer", ("3.10.4 Prompt", "what each reviewer is passed"),
              ("3.10.4 READING", "the request goes to the spec lens, and to correctness at QUICK")),
    **_checks("high_check", ("3.10.4.2 CHECK", "one fresh reviewer for all HIGH candidates")),
    **_checks("merge_findings", ("3.10.4 Findings file", "merge the raw files; never write the findings file")),
    **_prints("merge_findings", ("3.10.4.1 INCOMPLETE", "an incomplete line goes back to its reviewer")),
    **_judges("set_aside", ("3.10.4 Set aside", "rule on each SET ASIDE line before QA")),
    **_checks("ask_fix_chain", ("3.10.5.1", "no second patch on a fix that introduced a blocking finding")),
    **_judges("judge_fix_chain", ("3.10.5.1 Answer", "which way the FIX-CHAIN answer went is recorded")),
    **_checks("ask_reading", ("3.10.5.2.2", "a READING finding takes no small-fix path")),
    **_judges("judge_reading", ("3.10.5.2.2 Answer", "which reading ships is recorded")),
    **_checks("review_fail", ("3.10.5", "a blocking finding or UNDO goes back to BUILD")),
    **_checks("hard_stop", ("3.10.6", "past the hard stop no fix round opens")),
    **_checks("extra_round", ("3.10.6.2", "one NARROW round outside the counter for code no round saw"),
              ("3.10.6.4", "code a QA fix changed gets an extra round")),
    **_checks("known_risks", ("3.10.6.1", "record each open finding as a known risk")),
    **_checks("review_pass", ("3.10.6.2 Log", "the last round is logged with its own result, then QA")),
    **_checks("ask_audit", ("3.10.6.1.1", "a HIGH known risk ships only on Jorge's word")),
    **_checks("to_lane_m", ("3.1.1.5", "a HIGH, or a block after one fix, moves the fast lane to M")),
    **_checks("criteria", ("3.11 Criteria", "the script runs the criteria a command proves")),
    **_checks("docs_status", ("3.11 QA starts", "QA and the docs checks start together")),
    **_prints("_qa_prompt", ("3.11 Call qa", "what the QA agent is passed"),
              ("3.11 Depth after", "a first QA has no retest tags")),
    **_checks("_report", ("3.11 Head", "a report of another head is no round")),
    **_checks("qa_fail", ("3.11 IF FAIL", "a failed criterion goes back to BUILD")),
    **_checks("ask_missing_source", ("3.11 BLOCKED", "a blocked criterion raises MISSING-SOURCE and never ships")),
    **_checks("known_limit", ("3.11 KNOWN-LIMIT", "the architect rewrites a KNOWN-LIMIT criterion, then QA again")),
    **_checks("ask_qa_limit", ("3.11 Limit", "QA rounds stop at the limit")),
    **_checks("qa_audit", ("3.11 Audit after QA", "the audit runs on the head QA checked, before the delivery")),
    **_checks("docs_deliver", ("3.11 Apply", "docs checks are applied only after a passing QA")),
    **_checks("docs_check", ("3.11 Check", "one docs check for each doc, at most 8")),
    **_checks("_check_owed", ("3.11 Once more", "status once more, and one more delivery at most")),
    **_checks("docs_fix", ("3.11 Fallback", "a FALLBACK doc goes to a doc-only fix"),
              ("3.11 Notes", "a QA docs note is fixed before SHIP")),
    **_checks("sensitive_qa", ("3.11 Sensitive", "a script report of a delete or a migration still goes to the QA agent")),
    **_checks("stop_qa", ("3.11 Stop a void QA", "stop the QA and docs checks of a failed head, and keep their files")),
}
