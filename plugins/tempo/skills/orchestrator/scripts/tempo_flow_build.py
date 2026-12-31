"""TEMPO flow, BUILD and INTEGRATE: the next step of a task at these stages, from its state and facts
(docs/tempo-engine-design.md, section 4).

It reads and writes nothing and imports no TEMPO module but tempo_say. STAGES[stage](state, facts) -> (action, do, then, why), the
answer with no agent in flight; BESIDE[stage](state, facts) -> the same, or None when nothing goes on beside the agents
in flight; NEEDS[stage]: the facts the stage always needs; RULES: its part of the ledger. The keys of `facts` are those
of tempo_facts.gather plus what tempo_next.py adds. A command is printed between backticks, with every stored value
quoted; a value only the session holds is a <placeholder>.

The steps tell agents apart by their output file, and by a label the engine chose:
  builder-NN, output report-NN.md          a build or a fix of the order
  preflight-NN, output preflight-NN.md     its preflight
  reviewer-order-NN, review/order-NN.md    its order check
  architect                                any architect run
  integrator-<head>                        the integrator for that head
"""
import os
import re
import shlex

import tempo_say
from tempo_say import flat, one, rules

NEEDS = {"BUILD": ("orders", "reports", "order_checks", "runs", "log", "holds", "fix_round", "git", "names", "judged"),
         "INTEGRATE": ("orders", "reports", "runs", "log", "git", "integration", "integrate_run", "names", "judged")}


class Unknown(Exception):
    """A fact that a step needs is unknown; `args` names them."""


def known(value, name):
    if value is None:
        raise Unknown(name)
    return value


def q(value):
    """A stored value as one word of a command on one line."""
    return shlex.quote(flat(str(value)))


def cmd(command):
    return f"`{command}`"


def _nn(key):
    return key.rpartition("-")[2]


def _leaf(path):
    return str(path or "").replace("\\", "/").rpartition("/")[2]


def waves(orders):
    """{order: its wave, from 0}: a `(start)` dependency puts an order in a later wave than the one it depends on, an
    `(order)` one in the same or a later one. Orders of a slice folder are its own task's."""
    mine = {k: v for k, v in orders.items() if "/" not in k}
    depth = {}

    def of(key, seen):
        if key not in depth:
            depth[key] = max((of(d, seen | {key}) + (kind == "start") for d, kind in mine[key]["depends"]
                              if d in mine and d not in seen and d != key), default=0)
        return depth[key]

    for key in sorted(mine):
        of(key, frozenset())
    return depth


class Task:
    """The state and the facts of one task, as the steps read them."""

    def __init__(self, state, facts):
        self.state, self.facts = state, facts
        self.dir = facts["dir"]
        self.id = one(state.get("task") or facts["label"])
        names = facts["names"]
        for key in ("repo", "worktree_root", "cfg", "task_branch"):
            known(names.get(key), f"names.{key}")
        self.repo, self.cfg = names["repo"], names["cfg"]
        root = os.path.expanduser(names["worktree_root"])  # relative in the config: under the repo, not the shell's folder
        self.root = root if os.path.isabs(root) else f"{self.repo}/{root}"
        self.branch_name = names["task_branch"]
        self.task_head = known(facts["git"].get("task_head"), "git.task_head")
        self.orders = facts["orders"]
        self.depth = waves(self.orders)
        self.keys = sorted(self.depth, key=lambda k: (self.depth[k], int(_nn(k))))
        self.agents = state.get("agents") or {}

    # ---- the state ----

    def stored(self, key):
        return (self.state.get("work_orders") or {}).get(key) or {}

    def judged(self, code):
        return ((self.state.get("judgements") or {}).get(code) or {}).get("choice")

    def why_judged(self, code):
        return ((self.state.get("judgements") or {}).get(code) or {}).get("why") or ""

    def judged_at(self, code):
        """The position of the newest judgement `code`."""
        at = self.facts["judged"].get(code)
        if at is None:
            raise Unknown(f"judged.{code}")
        return at

    def git(self, key):
        return self.facts["git"]["orders"].get(key)

    def report(self, key):
        return self.facts["reports"].get(key)

    def failed(self, key):
        return (self.report(key) or {}).get("result") in ("BLOCKED", "FAIL") or self.stored(key).get("status") == "BLOCKED"

    def done(self, key):
        return self.stored(key).get("status") == "DONE" and not self.failed(key)

    def complete(self, key):
        """Built, and its work is in the task branch (or its branch is gone)."""
        return self.done(key) and (self.git(key) or {}).get("in_task", True)

    # ---- the agents ----

    def flight(self, name):
        return any(_leaf(a.get("output")) == name for a in self.agents.values())

    def building(self, key):
        return self.flight(f"report-{_nn(key)}.md") or self.flight(f"preflight-{_nn(key)}.md")

    def labelled(self, start):
        return any(str(a.get("label") or "").startswith(start) for a in self.agents.values())

    def integrating(self):
        return any(_integrator(a) for a in self.agents.values())

    def runs(self, *names):
        return [r for r in self.facts["runs"] if _leaf(r.get("output")) in names]

    def builds(self, key):
        return self.runs(f"report-{_nn(key)}.md")

    def built_at(self, key):
        return max((r["end"] or r["position"] for r in self.builds(key)), default=-1)

    def architect_after(self, position):
        return any(str(r.get("label") or "").startswith("architect") and r["position"] > position
                   and r["end"] is not None for r in self.facts["runs"])

    def amended(self, key):
        """An architect run that started after the last builder or preflight run of the order."""
        ends = [r["end"] or r["position"] for r in self.runs(f"report-{_nn(key)}.md", f"preflight-{_nn(key)}.md")]
        return bool(ends) and self.architect_after(max(ends))

    def taken(self, key, result=None):
        """An integrate, of `result` when one is given, was logged after the order's last build."""
        since = self.built_at(key)
        return any(x["stage"] == "INTEGRATE" and x["position"] > since and x["result"] != "BLOCKED"
                   and (result is None or x["result"] == result) for x in self.facts["log"])

    def open_for_check(self, key, code):
        """A built order whose head still owes what `code` judges: not one that an integrate took in already."""
        g = self.git(key)
        if not self.done(key) or not g or self.building(key):
            return False
        judged = any(x.startswith(f"{code}:{key}@") for x in self.state.get("judgements") or {})
        return not (g["in_task"] and (judged or self.taken(key)))

    # ---- the order check ----

    def check_runs(self, key):
        return self.runs(f"order-{_nn(key)}.md")

    def unfixed(self, key):
        """The order check found a HIGH or MEDIUM and no builder run that started after it has ended."""
        if not (self.facts["order_checks"].get(key) or {}).get("blocking"):
            return False
        after = max((r["end"] or r["position"] for r in self.check_runs(key)), default=None)
        return after is None or not any(r["position"] >= after and r["end"] is not None for r in self.builds(key))

    def dependents(self, key, kind="start"):
        out, seen = [key], []
        while out:
            top = out.pop()
            for k in self.keys:
                if k not in seen and any(d == top and (kind is None or x == kind) for d, x in self.orders[k]["depends"]):
                    seen.append(k)
                    out.append(k)
        return sorted(seen, key=self.keys.index)

    # ---- paths and commands ----

    def ceiling(self):
        """In a Fix round, the last wave of the orders it names: a later one waits, the task branch is red until the
        round is integrated or reviewed again. None outside a round."""
        named = (self.facts["fix_round"] or {}).get("orders") or {}
        return max((self.depth[k] for k in named if k in self.depth), default=None)

    def held_back(self, key):
        top = self.ceiling()
        return top is not None and self.depth[key] > top

    def worktree(self, key):
        return self.stored(key).get("worktree") or f"{self.root}/{self.id}-wo-{_nn(key)}"

    def int_tree(self):
        return f"{self.root}/{self.id}-int"

    def branch(self, key):
        stored = self.stored(key).get("branch")
        return q(stored) if stored else "<branch>"

    def names_line(self, key):
        return cmd(f"{self.cfg} names --repo {q(self.repo)} --branch {q(self.branch_name)} --wo {int(_nn(key))}")

    def setup_line(self, path):
        return f"run the lines {cmd(f'{self.cfg} setup --worktree {q(path)}')} prints"

    def state_cmd(self, word, *more):
        return tempo_say.state_cmd(self.facts, word, q(self.dir), *more)

    def judge(self, code):
        choices = "|".join(tempo_say.JUDGES[code.split(":")[0]])
        return cmd(self.state_cmd("judge", code, f"<{choices}>", '--why "<reason>"'))

    def started(self, *labels):
        return cmd(self.state_cmd("agent", "start", *(f"{x}=<id>" for x in labels)))

    def prompt(self, role, label, output, mode=None, inputs=(), fields=(), again=False):
        words = [tempo_say.script(self.facts, "tempo_prompt.py"), "make", q(self.dir), "--role", role]
        words += ["--mode", mode] if mode else []
        words += ["--label", label, "--output", output]
        words += [f"--input {q(f'{self.dir}/{flat(x)}')}" for x in inputs]
        if role == "architect" and self.state.get("brief"):  # orchestrator 1.0.11.3
            words += [f"--input {q(one(self.state['brief']))}", f"--input {q(self.dir + '/brief-check.txt')}"]
        words += [f"--field {q(f'{name}={value}')}" for name, value in fields]
        words += ["--again"] if again else []
        return cmd(" ".join(words))

    def spec_input(self):
        return [x for x in ("spec.md", "repro.md") if x in (self.facts.get("files") or ())]

    def read(self, name, rule):
        return f"read {self.facts['skill']}/references/{name}, {rule}"

    def architect(self, inputs, keys):
        """The architect AMEND call for the orders `keys`."""
        output = "repro.md" if self.state.get("flow") == "BUG" else \
            f"wo-{_nn(keys[0])}.md" if self.state.get("lane") == "S" else "spec.md"
        inputs = [*inputs, *self.spec_input(), *(f"wo-{_nn(k)}.md" for k in self.keys if not self.done(k) or k in keys)]
        tree = self.int_tree() if self.facts["integration"] else "NIL"
        return self.prompt("architect", "architect", output, "AMEND", dict.fromkeys(inputs),
                           [("integration worktree", tree)])

    def guard(self, ref):
        """The repro guard on `ref`, None when the task has none."""
        if self.state.get("flow") != "BUG":
            return None
        repro = known(self.facts.get("repro"), "repro")
        source = repro.get("source") or ""
        blob = re.sub(r"\s*\(from Commit\)", "", repro.get("blob") or "")
        if not (source or blob):
            return None
        words = [tempo_say.script(self.facts, "tempo_repro.py"), "check", "--repo", q(self.repo), "--ref", ref,
                 "--file", q(repro.get("file") or ""), "--name", q(repro.get("name") or "")]
        words += ["--source-hash", q(source)] if source else []
        return cmd(" ".join([*words, "--blob", q(blob)]))

    def repro_commit(self):
        repro = known(self.facts.get("repro"), "repro")
        return known(repro.get("commit") or None, "repro.commit").split()[0]

    def base(self):
        return known(self.state.get("base_commit"), "base_commit")


def head7(g):
    return g["head"][:7]


# ---------- BUILD ----------

def no_orders(t):
    if t.depth:
        return None
    line = t.prompt("architect", "architect", "wo-01.md", "HANDOFF", t.spec_input())
    return ("AGENT architect", [line], f"start it, then {t.started('architect')}",
            "the stage is BUILD and no Work Order is there")


def _open_plan(t):
    """The code `plan:<n>` of the newest ended architect run while the plan is OPEN, not judged or judged `return`; ""
    once it is SETTLED (spec §8 of the design). An architect in flight changes neither."""
    n = len(tempo_say.architect_runs(t.facts["runs"]))
    code = f"plan:{n}"
    return code if n and t.judged(code) in (None, "return") else ""


def plan_call(t):
    """The plan checks of the newest architect call, before any builder starts from its orders."""
    code = _open_plan(t)
    if not code or not t.orders or t.labelled("architect"):
        return None
    choice = t.judged(code)
    if choice is None:
        raise_to = "M" if t.state.get("lane") == "S" and not t.state.get("parent") else None
        do, then = tempo_say.plan_checks(t.facts, t.orders, code, raise_to)
        return "JUDGE plan", do, then, "the orders of this plan call are not checked"
    keys = [k for k in t.keys if not t.complete(k)] or t.keys
    do = [t.architect([], keys),
          f"failed checks: <the SLICE FAIL, cost and §5 lines that failed>; reason: {one(t.why_judged(code))}",
          t.read("build.md", "3.8 step 7")]
    return "AGENT amend", do, f"start it, then {t.started('architect')}", "the plan checks returned the orders"


def count_fail(t):
    fix = t.facts["fix_round"]
    if fix.get("source") != "INTEGRATE" or any(h > fix["position"] for h in t.facts["holds"]):
        return None
    return ("RUN count-fail",
            ["the integrate failed: it counts as a review round (3.9). On exit 1 or 2 of the command, ask again: the "
             "answer is the stop to raise"], cmd(t.state_cmd("bump", "review", "--hold")),
            "no `bump review --hold` followed the integrate FAIL")


def loop_limit(t):
    fix = t.facts["fix_round"]
    counters = t.state.get("counters") or {}
    limit = counters.get("review_limit")
    if fix.get("source") != "INTEGRATE" or not limit or counters.get("review", 0) <= limit:
        return None
    last = known(t.facts.get("decided"), "decided").get("LOOP-LIMIT")
    if last and last["position"] > fix["position"]:
        return None
    wait = cmd(t.state_cmd("wait", "esc-<N>.md"))
    do = [f"raise LOOP-LIMIT with the options of {t.facts['skill']}/SKILL.md §4.2 step 1.1.3: run no REVIEW or QA on a "
          f"red head. Write esc-<N>.md, then {wait}, and send the question as §4.2 says"]
    then = f"record the answer in esc-<N>.md §6, then {cmd(t.state_cmd('wait', '--clear'))}"
    return "ASK loop-limit", do, then, f"the review count {counters['review']} is past the limit {limit}"


def _round(t):
    fix = t.facts["fix_round"]
    orders = fix.get("orders")
    if orders is None:
        raise Unknown("fix_round.orders")
    return fix, {k: v for k, v in orders.items() if k in t.depth}


def _fix_files(fix):
    """The findings files of the fix round, for an agent's inputs: the one logged alone when the facts name no others."""
    names = fix.get("files") or ([fix["file"]] if fix["file"] else [])
    return [one(x) for x in names]


def _needs_amend(t, fix, key, what):
    return fix["source"] == "QA" or not what["small"]


def amend_findings(t):
    if not t.facts["fix_round"]:
        return None
    fix, orders = _round(t)
    keys = [k for k, v in orders.items() if _needs_amend(t, fix, k, v)]
    if not keys or t.architect_after(fix["position"]) or t.labelled("architect"):
        return None
    what = [f"{k}: {one(x)}" for k in keys for x in orders[k]["what"]]
    do = [*what, t.architect(_fix_files(fix), keys), f"read {t.facts['skill']}/references/review.md, 3.10.5.3"]
    return ("AGENT amend-findings", do, f"start it, then {t.started('architect')}",
            f"the {fix['source']} failure of {', '.join(keys)} is not a small fix")


def _prepare_fix(t, fix, key):
    """The words that make the order's worktree ready for a fix (3.8 step 9)."""
    wt, branch, g = t.worktree(key), t.branch(key), t.git(key)
    # a branch with commits the task branch lacks is checked out as it is: -B would move it off them
    held = g and not g["in_task"] and branch != "<branch>"
    at = f"{q(wt)} {branch}" if held else f"{q(wt)} -B {branch} {q(t.branch_name)}"
    add = cmd(f"git -C {q(t.repo)} worktree add {at}")
    record = cmd(t.state_cmd("wo", key, "--worktree", q(wt), "--branch", branch))
    named = f"the branch is the line of {t.names_line(key)}; " if branch == "<branch>" else ""
    out = f"{named}when {wt} is gone: {add}, {t.setup_line(wt)}, {record}"
    started = any(r["position"] > fix["position"] for r in t.builds(key))
    # only work an integrate took in is held by the task branch: an order it did not merge keeps its commits
    if g and not g["in_task"] and not started and t.taken(key, "PASS"):
        out += f"; its branch is no longer in the task branch: {cmd(f'git -C {q(wt)} reset --hard {q(t.branch_name)}')}"
    return one(out)


def _fix_prompt(t, key, inputs):
    opened = "yes" if t.state.get("pr") or t.state.get("prs") else "no"
    fields = [("worktree", t.worktree(key)), ("branch", t.stored(key).get("branch") or "<branch>"),
              ("fold fixes", "<git.fold_fixes>"), ("PR open", opened)]
    return t.prompt("builder", f"builder-{_nn(key)}", f"report-{_nn(key)}.md", "FIX",
                    [f"wo-{_nn(key)}.md", *inputs], fields)


def fix(t):
    if not t.facts["fix_round"]:
        return None
    round_, orders = _round(t)
    keys = []
    for k, what in orders.items():
        ran = any(r["position"] > round_["position"] and r["end"] is not None for r in t.builds(k))
        blocked = _needs_amend(t, round_, k, what) and not t.architect_after(round_["position"])
        if not ran and not blocked and not t.building(k):
            keys.append(k)
    if not keys:
        return None
    inputs = _fix_files(round_)
    do = [f"{k}: {'; '.join(one(x) for x in orders[k]['what'])}. {_prepare_fix(t, round_, k)}; then "
          f"{_fix_prompt(t, k, inputs)}" for k in keys]
    then = ("continue the builder that built each order (--again on its prompt), or start a new one, then "
            f"{t.started(*(f'builder-{_nn(k)}' for k in keys))}")
    return "AGENT fix", do, then, f"the {round_['source']} failure owes a fix of {', '.join(keys)}"


def wo_done(t):
    keys = [k for k in t.keys if (t.report(k) or {}).get("result") == "PASS"
            and t.stored(k).get("status") != "DONE" and not t.building(k)]
    if not keys:
        return None
    then = "; ".join(cmd(t.state_cmd("wo", k, "--status", "DONE")) for k in keys)
    do = [f"{k}: its report is in and passed" for k in keys]
    return "RUN wo-done", do, then, "a report passed and its order is not DONE"


def _architect_step(t, keys, why):
    reports = [f"report-{_nn(k)}.md" for k in keys if t.report(k)]
    do = [t.architect(reports, keys), t.read("after-stage.md", "2.4") + ", for a source the architect reports missing",
          t.read("build.md", "3.8 step 7")]
    return "AGENT amend", do, f"start it, then {t.started('architect')}", why


def amend(t):
    keys = [k for k in t.keys if t.failed(k) and not t.building(k) and not t.amended(k)]
    if not keys or t.labelled("architect"):
        return None
    return _architect_step(t, keys, f"blocked: {', '.join(keys)}")


def _listed(items):
    return ", ".join(one(x) for x in items) or "none"


def _carried_out(t, code, key, choice):
    """What a `fix` or `amend` still owes of the order: "architect", "builder", or "" once its runs ended."""
    since = t.judged_at(code)
    if choice == "amend":
        ends = [r["end"] for r in tempo_say.architect_runs(t.facts["runs"]) if r["position"] > since]
        if not ends:
            return "architect"
        since = min(ends)
    return "" if any(r["position"] > since and r["end"] is not None for r in t.builds(key)) else "builder"


def scope(t):
    owed, rework, redo, before = [], [], [], {}
    for k in t.keys:
        if not t.open_for_check(k, "scope"):
            continue
        code = f"scope:{k}@{head7(t.git(k))}"
        choice = t.judged(code)
        if choice is None:
            owed.append((k, code))
        elif choice in ("fix", "amend"):
            left = _carried_out(t, code, k, choice)
            if left:
                (redo if left == "architect" else rework).append(k)
            else:  # done, and the head is the one judged: it is checked again
                owed.append((k, code))
                before[k] = f". It was judged `{choice}` before, and the rebuild made no commit"
    if owed:
        do = []
        for k, code in owed:
            g = t.git(k)
            found = {name: known(g.get(name), f"git.{k}.{name}") for name in ("outside", "keep_out", "local_ids")}
            line = (f"{k} at {head7(g)}: outside §3 IN: {_listed(found['outside'])}. Keep-out paths: "
                    f"{_listed(found['keep_out'])}. Local ids: {_listed(found['local_ids'])}")
            line += before.get(k, "")
            guard = t.guard(t.branch(k))
            do.append(line + (f". The repro guard shall pass: {guard}" if guard else ""))
        do.append(t.read("build.md", "3.8 step 6"))
        then = "; ".join(t.judge(code) for _, code in owed)
        return "JUDGE scope", do, then, "the scope of a built head is not judged"
    if redo and not t.labelled("architect"):
        return _architect_step(t, redo, f"the scope check of {', '.join(redo)} asks for an amendment")
    if rework:
        do = [f"{k}: the scope check said: {one(t.why_judged(f'scope:{k}@{head7(t.git(k))}'))}. "
              f"{_fix_prompt(t, k, [])}" for k in rework]
        then = f"continue the same builder, then {t.started(*(f'builder-{_nn(k)}' for k in rework))}"
        return "AGENT fix", [*do, t.read("build.md", "3.8 step 6")], then, "the scope check asks for a new commit"
    return None


def _asked_lines(t, key):
    """The deviation lines of the order's report that are asked about."""
    return [(kind, x) for kind, x in (t.report(key) or {}).get("deviations") or []
            if kind in ("CRITERION", "CONTENT", "CUT") or "now stale" in x]


def _cleared(t, key):
    """CLEARED, which its order check and the chain need: no builder of it in flight, its scope judged `pass` at its
    head, and each deviation that is asked about judged at that head."""
    g = t.git(key)
    if not g or t.building(key) or t.judged(f"scope:{key}@{head7(g)}") != "pass":
        return False
    return not _asked_lines(t, key) or t.judged(f"deviation:{key}@{head7(g)}") is not None


def deviation(t):
    do, codes = [], []
    for k in t.keys:
        lines = _asked_lines(t, k)
        if not lines or not t.open_for_check(k, "deviation"):
            continue
        code = f"deviation:{k}@{head7(t.git(k))}"
        if t.judged(code) is None:
            codes.append(code)
            do += [f"{k} {kind}: {one(x)}" for kind, x in lines]
    if not codes:
        return None
    do.append(t.read("build.md", "3.8 step 6.1"))
    return ("JUDGE deviation", do, "; ".join(t.judge(c) for c in codes),
            "a report departs from its order and that is not judged")


def _checkable(t):
    """The orders that may owe an order check: lane L, not a pattern task, and a later order builds on them."""
    limits = t.facts.get("limits") or {}
    if t.state.get("lane") in ("S", "M") or t.state.get("pattern") or limits.get("order_check") is False:
        return []
    return [k for k in t.keys if t.open_for_check(k, "scope") and t.dependents(k, None)]


def _check_start(t, key):
    """Where the order's own commits begin. Once it is in the task branch `start` is its head, so the head of the order
    of the wave before it, else the base commit."""
    g = t.git(key)
    if g["start"] != g["head"]:
        return g["start"]
    before = [d for d, _ in t.orders[key]["depends"] if t.depth.get(d) == t.depth[key] - 1 and t.git(d)]
    return t.git(before[-1])["head"] if before else t.base()


def order_check_owed(t):
    keys = [k for k in _checkable(t) if not t.stored(k).get("check") and _cleared(t, k)]
    if not keys:
        return None
    do, then = [], []
    for k in keys:
        g = t.git(k)
        sens = (f"{tempo_say.script(t.facts, 'tempo_sensitive.py')} --repo {q(t.repo)} --base {q(_check_start(t, k))} "
                f"--head {q(g['head'])}")
        do.append(f"{k}: {cmd(sens)}: owed on `SENSITIVE: YES` or exit 2, else no")
        then.append(cmd(t.state_cmd("wo", k, "--check", "<owed|no>")))
    return "RUN order-check-owed", do, "; ".join(then), "whether an order check is owed is not recorded"


def order_check(t):
    keys = [k for k in t.keys if t.stored(k).get("check") == "owed" and k not in t.facts["order_checks"]
            and t.done(k) and _cleared(t, k) and not t.flight(f"order-{_nn(k)}.md")]
    if not keys:
        return None
    do = []
    for k in keys:
        do.append(f"{k}: " + t.prompt("reviewer", f"reviewer-order-{_nn(k)}", f"review/order-{_nn(k)}.md",
                                      inputs=[f"wo-{_nn(k)}.md", f"report-{_nn(k)}.md"],
                                      fields=[("lens", "ORDER"), ("start", _check_start(t, k)),
                                              ("branch", t.stored(k).get("branch") or "<branch>"),
                                              ("sensitive", "<the SENSITIVE: lines>")]))
    do.append(t.read("build.md", "3.8 step 6.2"))
    then = f"start each with model sonnet, then {t.started(*(f'reviewer-order-{_nn(k)}' for k in keys))}"
    return "AGENT order-check", do, then, "an order check is owed and has no result"


def order_fix(t):
    keys = [k for k in t.keys if t.stored(k).get("check") == "owed" and t.done(k) and t.unfixed(k)
            and not t.building(k)]
    if not keys:
        return None
    do = [f"{k}: {_fix_prompt(t, k, [f'review/order-{_nn(k)}.md'])}" for k in keys]
    do.append(t.read("build.md", "3.8 steps 6.2 and 8.1"))
    then = f"continue the same builder, then {t.started(*(f'builder-{_nn(k)}' for k in keys))}"
    return "AGENT order-fix", do, then, "the order check found a HIGH or MEDIUM"


def _chain_only(t, key, later):
    """Whether the task branch holds nothing but the chain of `key` and `later`: no order beside them in a wave, and no
    integrate since `key` was first built."""
    alone = all([x for x in t.keys if t.depth[x] == t.depth[k]] == [k] for k in (key, *later))
    since = min((r["position"] for r in t.builds(key)), default=-1)
    return alone and not any(x["stage"] == "INTEGRATE" and x["position"] > since for x in t.facts["log"])


def chain_rebase(t):
    if t.facts["fix_round"] or t.state.get("pr") or t.state.get("prs"):
        return None  # the fix goes in by the next integrate
    for k in t.keys:
        g = t.git(k)
        if not g or g["in_task"] or not (t.facts["order_checks"].get(k) or {}).get("blocking") or t.unfixed(k):
            continue
        later = [d for d in t.dependents(k) if t.done(d) and t.git(d)]
        if not later or any(t.building(d) for d in later) or not _chain_only(t, k, later):
            continue
        do, before = [], k
        for d in later:  # the fork point comes from the reflog of the branch below, which holds its head from before
            onto = t.branch(before)
            rebase = cmd(f"git -C {q(t.worktree(d))} rebase --fork-point --onto {onto} {onto}")
            do.append(f"{d}: {rebase}; then continue its builder to run §5 again")
            before = d
        last = t.branch(before)
        do.append(f"then move the task branch to the last of them: {cmd(f'git -C {q(t.int_tree())} reset --hard {last}')}"
                  f" when that worktree has it checked out and is clean, else "
                  f"{cmd(f'git -C {q(t.repo)} branch -f {q(t.branch_name)} {last}')}")
        do.append(t.read("build.md", "3.8 step 8.1 (a conflict, a red run)"))
        then = f"record each builder you continue: {t.started(*(f'builder-{_nn(d)}' for d in later))}"
        return "RUN chain-rebase", do, then, f"the fix of {k} came after later orders were built on it"
    return None


def chain_forward(t):
    for k in t.keys:
        alone = [x for x in t.keys if t.depth[x] == t.depth[k]] == [k]
        later = [x for x in t.dependents(k) if t.depth[x] == t.depth[k] + 1]
        g = t.git(k)
        if not (alone and later and g and t.done(k) and not g["in_task"] and _cleared(t, k)):
            continue
        if any(t.done(x) for x in later) or t.unfixed(k):
            continue
        if k in _checkable(t) and not t.stored(k).get("check"):
            continue
        tree, branch = q(t.int_tree()), t.branch(k)
        line = (f"if [ -e {tree} ]; then git -C {tree} merge --ff-only {branch}; else git -C {q(t.repo)} fetch . "
                f"{branch}:{q(t.branch_name)}; fi")
        return ("RUN chain-forward", [cmd(line)], "nothing to record: ask again, the task branch holds it",
                f"{k} is alone in its wave and {', '.join(later)} builds on it")
    return None


def _start_of(t, key):
    if t.depth[key]:
        return q(t.branch_name)
    return q(t.repro_commit() if t.state.get("flow") == "BUG" else t.base())


def _low_notes(t):
    """The pre-check file, for the builders, when its notes were not amended into the plan."""
    name = "review/spec-precheck.md"
    if name not in (t.facts.get("files") or ()):
        return []
    found = t.facts.get("precheck")
    if found is None:
        raise Unknown("precheck")
    return [] if found.get("blocking") else [name]


def _wave_line(t, key):
    nn, wt = _nn(key), t.worktree(key)
    inputs = [f"wo-{nn}.md", *t.spec_input(), *_low_notes(t)]
    preflighted = bool(t.runs(f"preflight-{nn}.md"))
    fields = [("worktree", wt), ("branch", t.stored(key).get("branch") or "<branch>")]
    call = t.prompt("builder", f"builder-{nn}", f"report-{nn}.md", "BUILD", inputs, fields, again=preflighted)
    if preflighted:
        call += " (continue the builder of its preflight; when it cannot be reached, the same call without --again)"
    issued = cmd(t.state_cmd("wo", key, "--worktree", q(wt), "--branch", t.branch(key), "--status ISSUED"))
    if t.git(key) and t.stored(key).get("branch"):
        return one(f"{key}: its worktree {wt} is there, use it as it is; {issued}; {call}")
    add = cmd(f"git -C {q(t.repo)} worktree add {q(wt)} -b {t.branch(key)} {_start_of(t, key)}")
    return one(f"{key}: <branch> is the line of {t.names_line(key)}; {add}; {t.setup_line(wt)}; {issued}; {call}")


def _preflight_line(t, key):
    nn = _nn(key)
    inputs = [f"wo-{nn}.md", *t.spec_input(), *(f"wo-{_nn(d)}.md" for d, _ in t.orders[key]["depends"] if d in t.depth)]
    return f"{key}: " + t.prompt("builder", f"preflight-{nn}", f"preflight-{nn}.md", "PREFLIGHT", inputs,
                                 [("task branch", t.branch_name)])


def wave(t, alone=False):
    """The orders that can start, then preflights of later ones. `alone`: preflights with nothing to start."""
    held = {d for k in t.keys if t.unfixed(k) for d in t.dependents(k)}
    starting = [k for k in t.keys if not t.done(k) and not t.building(k) and k not in held and not t.held_back(k)
                and (not t.report(k) or t.failed(k))
                and (not t.failed(k) or t.amended(k))
                and all(t.complete(d) for d, kind in t.orders[k]["depends"] if kind == "start" and d in t.depth)]
    current = min((t.depth[k] for k in t.keys if not t.complete(k)), default=0)
    later = [k for k in t.keys if t.depth[k] > current and k not in starting and not t.stored(k).get("status")
             and not t.building(k) and not t.report(k) and not t.runs(f"report-{_nn(k)}.md", f"preflight-{_nn(k)}.md")]
    most = (t.facts.get("limits") or {}).get("max_parallel_builders")
    if most is not None:
        busy = sum(t.building(k) for k in t.keys)
        later = later[:max(most - busy - len(starting), 0)]
    if not starting and not (alone and later):
        return None
    do = [_wave_line(t, k) for k in starting] + [_preflight_line(t, k) for k in later]
    if starting:
        do.append(t.read("build.md", "3.8 steps 2, 3 and 4.1"))
    labels = [f"builder-{_nn(k)}" for k in starting] + [f"preflight-{_nn(k)}" for k in later]
    then = f"start them all in one message, then {t.started(*labels)}"
    if "prompts/common.json" not in (t.facts.get("files") or ()):
        then = "set the shared facts first (`tempo_prompt.py common`, 2.7), " + then
    if later:
        then += ("; a preflight that replies BLOCKED: "
                 + cmd(t.state_cmd("wo", "<WO-NN>", "--status BLOCKED")))
        if most is None:
            then += "; start no more than limits.max_parallel_builders from the config at once"
    code = "AGENT wave" if starting else "AGENT preflight"
    why = f"{', '.join(starting)} can start" if starting else "places are free for a preflight"
    return code, do, then, why


def build_done(t):
    waiting = [k for k in t.keys if not t.done(k)]
    current = min((t.depth[k] for k in t.keys if not t.complete(k)), default=None)
    if any(t.held_back(k) for k in waiting):  # a round's fix with no commit goes to INTEGRATE, not to the next wave
        current = t.ceiling() if current is None else min(current, t.ceiling())
    if any(current is None or t.depth[k] <= current for k in waiting):
        return None
    last = [k for k in t.keys if t.done(k) and (current is None or t.depth[k] <= current)]
    report = f"report-{_nn(max(last, key=lambda k: (t.depth[k], int(_nn(k)))))}.md"
    return ("RUN build-done", ["the wave is built and checked"],
            cmd(t.state_cmd("log", "BUILD", report, "PASS", "--to INTEGRATE")),
            "every order of the wave has passed its checks")


BUILD_STEPS = (no_orders, count_fail, loop_limit, plan_call, amend_findings, fix, wo_done, amend, scope, deviation,
               order_check_owed, order_check, order_fix, chain_rebase, chain_forward, wave, build_done)
BUILD_BESIDE = (plan_call, amend_findings, fix, wo_done, amend, scope, deviation, order_check_owed, order_check, order_fix,
                chain_forward, lambda t: wave(t, alone=True))
FIX_ROUND = (count_fail, loop_limit, amend_findings, fix)


# ---------- INTEGRATE ----------

def _taken(t):
    """The built orders this integrate takes in, in dependency order."""
    out = [k for k in t.keys if t.done(k) and t.git(k) and t.stored(k).get("branch") and not t.taken(k, "PASS")]
    ordered = []

    def add(key, seen):
        for d, _ in t.orders[key]["depends"]:
            if d in out and d not in seen:
                add(d, seen | {key})
        if key not in ordered:
            ordered.append(key)

    for k in out:
        add(k, {k})
    return ordered


def _subject(t):
    keys = _taken(t)
    head = t.git(keys[-1])["head"] if keys else t.task_head
    return head[:7]


def _kind(t):
    if any(not t.done(k) for k in t.keys):
        return "WAVE"
    reviewed = any(x["stage"] == "INTEGRATE" and x["result"] == "PASS" and x["to"] == "REVIEW" for x in t.facts["log"])
    return "FIX" if reviewed else "LAST"


def _overlap(t):
    return str((t.state.get("overlap") or {}).get("head") or "")


def _same(a, b):
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def _call(t, merge_only=False, beside=False, rebase=False):
    """The full tempo_integrate.py call, through tempo_run.py."""
    run = t.facts["integrate_run"]
    where = t.int_tree() if run or t.facts["integration"] else t.repo
    kind = [_kind(t)]
    if rebase:  # on unmerged work the target is the `ONTO:` commit that `<base> below` printed (1.0.9.1)
        base = known(t.facts["names"].get("base_branch"), "names.base_branch")
        kind = ["REBASE", "--onto", "<ONTO commit>" if t.state.get("below") else q(f"origin/{base}")]
    words = [tempo_say.script(t.facts, "tempo_run.py"), "--task", q(t.dir), "--in", q(where), "--label integrate",
             *(["--max 5"] if beside else []), "--", tempo_say.script(t.facts, "tempo_integrate.py"), q(t.dir),
             "--kind", *kind, "--cfg", q(t.cfg), "--repo", q(t.repo), "--worktree", q(t.int_tree()),
             "--task-branch", q(t.branch_name), "--base", q(t.base()), "--base-branch",
             q(known(t.facts["names"].get("base_branch"), "names.base_branch"))]
    orders = [f"{k}={t.stored(k)['branch']}" for k in _taken(t)]
    words += [f"--order {q(x)}" for x in orders]
    if t.state.get("flow") == "BUG":
        repro = known(t.facts.get("repro"), "repro")
        words += ["--start", q(t.repro_commit())] if not t.task_head else []
        words += ["--repro", q(repro["file"])] if repro.get("file") else []
    words += ["--critical"] if t.state.get("critical") else []
    words += ["--merge-only"] if merge_only else []
    return cmd(" ".join(words))


def _options(t):
    return ("add, when they apply: --docs, --home and --adr (UPDATE on, home ACTIVE), --message and --commit-arg "
            f"(`{t.cfg} names`), --extra per command of a standing decision; first the dupes check (1.7.0)")


def _integrator(agent):
    """An agent or run of the integrator: by its label, or by the report it writes, since the session picks the label."""
    return str(agent.get("label") or "").startswith("integrator") \
        or bool(re.fullmatch(r"integration(-docs-\d+)?\.md", _leaf(agent.get("output"))))


def _asked(t):
    """The head whose integrate asked for the integrator, when it has not run for it yet; "" otherwise. The judgement
    holds only while no integrate run started and no integrator ended after it."""
    head = _overlap(t)[:7] or _subject(t)
    code = f"integrate:{head}"
    if t.judged(code) != "agent":
        return ""
    since, run = t.judged_at(code), t.facts["integrate_run"]
    if run and run["position"] > since:
        return ""
    ran = any(_integrator(r) and r["end"] is not None and r["end"] > since for r in t.facts["runs"])
    return "" if ran else head


def _may_be_new(t, report):
    """Whether the report can be what this integrate wrote: an earlier round's stays on disk under the same name, on the
    same head when the newer run stopped before it merged or only merged."""
    run = t.facts["integrate_run"]
    if run.get("status") in ("running", "dead") or t.integrating() or _asked(t):
        return False
    if run:
        if run.get("started") is None:
            raise Unknown("integrate_run.started")
        if report.get("at") is None:
            raise Unknown("integration.at")
        if report["at"] < run["started"]:
            return False
    returned = {x.split()[0].rstrip(":") for x in report.get("returned") or [] if x.split()}
    for k in _taken(t):
        if t.git(k)["in_task"]:
            continue
        # not merged: only the integrator returns such an order, after the order's last build
        if report["result"] != "FAIL" or k not in returned or not any(
                _integrator(r) and r["position"] > t.built_at(k)
                and r["end"] is not None for r in t.facts["runs"]):
            return False
    return True


def _accepted(t):
    """The newest integration report, when it is the result of this integrate."""
    report, run = t.facts["integration"], t.facts["integrate_run"]
    head = report.get("head")
    if not head or not _may_be_new(t, report):
        return None
    if _overlap(t):
        return report if _same(head, _overlap(t)) else None
    newest = max((t.built_at(k) for k in t.keys if t.done(k)), default=-1)
    return report if _same(head, t.task_head) and run and run["position"] > newest else None


def overlap_moved(t):
    """A result on a head the integrate moved to after the overlap was recorded (3.9.1 step 6)."""
    report, run = t.facts["integration"], t.facts["integrate_run"]
    head = report.get("head")
    if (not _overlap(t) or run.get("status") != "ended" or _same(head, _overlap(t)) or not _same(head, t.task_head)
            or not _may_be_new(t, report)):
        return None
    return ("RUN overlap", [f"stop what runs on {_overlap(t)[:7]}: it voids its review and QA"],
            cmd(t.state_cmd("overlap", "--head", q(head))), "the integrate ended on another head than the overlap's")


def lane_limits(t):
    report = _accepted(t)
    if not t.state.get("fast") or not report or report["result"] != "PASS" or _kind(t) == "WAVE":
        return None
    head = report["head"]
    code = f"lane-limits:{head[:7]}"
    choice = t.judged(code)
    if choice is None:
        line = (f"{tempo_say.script(t.facts, 'tempo_lane.py')} {q(t.dir)} --repo {q(t.repo)} --base {q(t.base())} "
                f"--head {q(head)}")
        do = [f"{cmd(line)}: `LANE: S` is s, `LANE: M` is m. With `kept (set by Jorge)`, write the reasons to "
              f"{t.dir}/lane.md"]
        return "RUN lane-limits", do, t.judge(code), f"the fast lane's limits are not checked on {head[:7]}"
    if choice == "m" and not t.state.get("keep_lane"):
        return tempo_say.to_lane_m(t.state, t.facts, [t.why_judged(code) or "a limit of the fast lane"])
    return None


def integrate_pass(t):
    report = _accepted(t)
    if not report or report["result"] != "PASS":
        return None
    name = one(report["file"])
    to = "BUILD" if _kind(t) == "WAVE" else "REVIEW"
    if to == "BUILD":
        step = "Build the next wave (3.8)"
    else:
        step = f"Route the review of {report['head'][:7]} (3.9.1)" if _overlap(t) else "REVIEW (3.10)"
    log = cmd(t.state_cmd("log", "INTEGRATE", q(name), "PASS", f"--to {to}", f"--next {q(step)}"))
    return ("RUN integrate-pass", [f"the NOTE: lines of {t.dir}/{name} §4 are for the PR"], log,
            f"{name} passed on {report['head'][:7]}")


def integrate_fail(t):
    report = _accepted(t)
    if not report or report["result"] != "FAIL":
        return None
    name = one(report["file"])
    ids = [q(x) for x in t.agents]
    run = f"{tempo_say.script(t.facts, 'tempo_run.py')} --task {q(t.dir)}"
    qa = f"{t.root}/{t.id}-qa"
    procs = f"{tempo_say.script(t.facts, 'tempo_procs.py')} teardown --task {q(t.dir)} --services-only"
    do = [f"TaskStop {' '.join(ids) or 'each agent of this head still running'}",
          f"{cmd(f'{run} status')}, then {cmd(f'{run} stop <ID>')} for every run still RUNNING",
          cmd(t.state_cmd("agent", "done", *(ids or ["<id>"]))) + ("" if ids else " when one is listed"),
          cmd(procs),
          f"when {qa} is there: run the lines {cmd(f'{t.cfg} teardown --worktree {q(qa)}')} prints, then "
          f"{cmd(f'git -C {q(t.repo)} worktree remove {q(qa)}')}"]
    log = cmd(t.state_cmd("log", "INTEGRATE", q(name), "FAIL", "--to BUILD",
                          "--next 'Count the integrate FAIL and rebuild (3.9)'"))
    returned = "; ".join(one(x) for x in report.get("returned") or []) or "see §6"
    return "RUN integrate-fail", do, log, f"{name} failed: {returned}"


def review_beside(t):
    overlap = t.state.get("overlap")
    if not overlap or overlap.get("took"):
        return None
    head = _overlap(t)[:7]
    do = [f"start the review round on {head} by {t.facts['skill']}/references/review.md (3.10): {cmd(t.state_cmd('bump', 'review'))}, "
          f"then the reviewers, each with --field 'integrate=RUNNING on {head}'"]
    run = t.facts["integrate_run"]
    if run.get("status") == "running":
        do.append(f"then wait for the integrate: {_wait(t, run)}")
    else:
        do.append(f"in the same message, the rest of the integrate: {_call(t, beside=True)}")
    do.append(t.read("integrate.md", "3.9.1"))
    then = f"record each reviewer as it starts ({cmd(t.state_cmd('agent', 'start', '<label>=<id>'))})"
    return "AGENT review-beside", do, then, f"the overlap of {head} has no review round"


def _wait(t, run):
    return cmd(f"{tempo_say.script(t.facts, 'tempo_run.py')} --task {q(t.dir)} wait {q(run['id'])}")


def integrate_wait(t):
    run = t.facts["integrate_run"]
    if run.get("status") != "running" or t.integrating():
        return None
    head = _overlap(t)[:7]
    then = f"read the INTEGRATE: line it ends with, then ask again. On INTEGRATE: AGENT, " \
           f"{t.judge(f'integrate:{head or _subject(t)}')}"
    return "RUN integrate-wait", [_wait(t, run)], then, "the run of this integrate goes on"


def base_drift(t):
    if _overlap(t) or _kind(t) == "WAVE":
        return None
    subject = _subject(t)
    if not subject or t.judged(f"drift:{subject}"):
        return None
    base = q(known(t.facts["names"].get("base_branch"), "names.base_branch"))
    do = []
    if not t.task_head:
        start = t.repro_commit() if t.state.get("flow") == "BUG" else t.base()
        do.append(f"create the task branch: {cmd(f'git -C {q(t.repo)} branch {q(t.branch_name)} {q(start)}')}")
    diff = f"git -C {q(t.repo)} diff --name-only"
    paths = [cmd(f"{diff} {q(t.base())}..{q(t.branch_name)}")]
    paths += [cmd(f"{diff} {q(t.git(k)['start'])}..{t.branch(k)}") for k in _taken(t)]
    fetch = cmd(f"git -C {q(t.repo)} fetch origin {base}")
    moved = cmd(f"{diff} {q(t.base())}..{q('origin/' + str(t.facts['names']['base_branch']))}")
    do.append(f"{fetch}, then {moved}. The task's paths: {', '.join(paths)}")
    if t.state.get("below"):
        do.append("the task builds on unmerged work: `<base> below` in place of the fetch (1.0.9.1)")
    do.append(f"IF a path is in both, THEN rebase first: {_call(t, rebase=True)}. "
              + t.read("integrate.md", "3.9 Base drift"))
    then = (f"{t.judge(f'drift:{subject}')}; after a rebase, set --base-commit and judge the new head "
            "`rebased`")
    return "RUN base-drift", do, then, f"the base drift before this integrate is not judged ({subject})"


def repro_guard(t):
    if _overlap(t):
        return None
    subject = _subject(t)
    if t.judged(f"drift:{subject}") != "rebased" or t.judged(f"repro-guard:{subject}") == "pass":
        return None
    guard = t.guard(q(t.branch_name))
    if not guard:
        return None
    do = [f"the rebase may have changed the reproduction test: {guard}"]
    if t.judged(f"repro-guard:{subject}") == "fail":
        do.append("it failed: run it at the head from before the rebase, then record pass only after a reviewer "
                  "(lens REPRO-CHANGE) said FOLLOWS-BASE and repro.md holds the new hashes. "
                  + t.read("integrate.md", "3.9 Repro test after a rebase"))
    return "RUN repro-guard", do, t.judge(f"repro-guard:{subject}"), "the repro guard after the rebase has not passed"


def integrator(t):
    head = _asked(t)
    label = f"integrator-{head}"
    if not head or t.integrating():
        return None
    fields = [("reason", "<the INTEGRATE: AGENT reason>"), ("integrate call", "<the integrate call it ended>"),
              ("task branch", t.branch_name), ("base", t.base()), ("integration worktree", t.int_tree())]
    inputs = [f"report-{_nn(k)}.md" for k in _taken(t) if t.report(k)]
    do = [t.prompt("integrator", label, "integration.md", "MERGE", inputs, fields), _call(t),
          t.read("integrate.md", "3.9 Its answer")]
    return "AGENT integrator", do, f"start it, then {t.started(label)}", "the integrate asked for the integrator"


def start_integrate(t):
    if t.integrating() or t.facts["integrate_run"].get("status") == "running":
        return None
    overlap = _overlap(t)
    head = overlap[:7] or _subject(t)
    agent = t.judge(f"integrate:{head}")
    do_more = [_options(t), t.read("integrate.md", "3.9 Run it and Its answer")]
    if overlap:
        return ("RUN integrate", [_call(t, beside=True), *do_more],
                f"record the ID it printed, then wait for it. On INTEGRATE: AGENT, {agent}",
                f"the integrate of {head} has no result and no run of it goes on")
    if _kind(t) == "WAVE" or t.state.get("fast"):
        return ("RUN integrate", [_call(t), *do_more],
                f"ask again when it ends. On INTEGRATE: AGENT, {agent}",
                "this integrate runs with no review beside it")
    then = (f"{cmd(t.state_cmd('overlap', '--head <H>'))}, the head of the INTEGRATE: MERGED line; on BARS: NONE run "
            f"the same call without --merge-only instead. On INTEGRATE: AGENT, {agent}")
    return "RUN merge", [_call(t, merge_only=True), *do_more], then, "the orders are not merged for this integrate"


INTEGRATE_STEPS = (overlap_moved, integrate_fail, lane_limits, integrate_pass, review_beside, integrate_wait,
                   base_drift, repro_guard, integrator, start_integrate)


def _integrate_beside(t):
    if not t.state.get("overlap"):
        return None
    answer = _first(t, (overlap_moved, integrate_fail, integrate_pass, integrate_wait, integrator, start_integrate))
    if not answer:
        return None
    action, do, then, why = answer
    if action != "RUN integrate-fail":
        do = [*do, "beside the reviewers, act on nothing from the review or QA until the integrate is in, but for the "
                   "exceptions of 3.9.1 steps 4 and 5 (references/integrate.md)"]
    return action, do, then, why


# ---------- the stages ----------

# The answers that start or continue a builder. BUILD gives none while the plan is OPEN: its orders failed their checks
# or have had none. `JUDGE deviation` is one, since its rule continues the builder (3.8.6.1).
BUILDER_STEPS = frozenset(("AGENT wave", "AGENT preflight", "AGENT fix", "AGENT order-fix", "RUN chain-rebase",
                           "JUDGE deviation"))


def _first(t, steps):
    for step in steps:
        answer = step(t)
        if answer and not (answer[0] in BUILDER_STEPS and t.state.get("stage") == "BUILD" and _open_plan(t)):
            return answer
    return None


def _missing(stage, facts):
    return [name for name in NEEDS[stage] if facts.get(name) is None]


def _decide(stage, state, facts, steps):
    missing = _missing(stage, facts)
    if missing:
        return tempo_say.unplaced(state, facts, missing)
    try:
        answer = _first(Task(state, facts), steps)
    except Unknown as e:
        answer = tempo_say.unplaced(state, facts, list(e.args))
        if e.args == ("fix_round.orders",):
            do = [*answer[1], f"read {facts['skill']}/references/pr-changes.md (3.10.7): the orders of this round are "
                              "in no file"]
            answer = answer[0], do, answer[2], answer[3]
        return answer
    return answer or tempo_say.unplaced(state, facts, ["orders"])


def _beside(stage, state, facts, run):
    if _missing(stage, facts):
        return None
    try:
        return run(Task(state, facts))
    except Unknown:
        return None


def build(state, facts):
    return _decide("BUILD", state, facts, BUILD_STEPS)


def integrate(state, facts):
    return _decide("INTEGRATE", state, facts, INTEGRATE_STEPS)


def beside_build(state, facts):
    return _beside("BUILD", state, facts, lambda t: _first(t, BUILD_BESIDE))


def beside_integrate(state, facts):
    return _beside("INTEGRATE", state, facts, _integrate_beside)


STAGES = {"BUILD": build, "INTEGRATE": integrate}
BESIDE = {"BUILD": beside_build, "INTEGRATE": beside_integrate}


# ---------- the ledger ----------

def _checks(function, *rows):
    return rules("CHECK", f"tempo_flow_build.{function}", rows)


def _prints(function, *rows):
    return rules("PRINT", f"tempo_flow_build.{function}", rows)


BUILD_MD, INTEGRATE_MD = "references/build.md", "references/integrate.md"

RULES = {
    **_prints("_wave_line",
              ("3.8.1", "one worktree per order: wave 1 from the base commit or repro branch, later ones from the task branch"),
              ("3.8.2", "prepare each worktree with the setup lines"),
              ("3.8.3", "record the worktree and branch, status ISSUED")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.2 A failed setup line", "stop that order; HARD-TO-UNDO for a secret or dependency, else fix the config"),
        ("3.8.3 Order header", "write the worktree path and branch into the order header"),
    )),
    **_checks("wave",
              ("3.8.4", "call a builder for every order of the wave at once, and preflight later ones up to the limit")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.4.1", "a preflight edits nothing and replies READY or BLOCKED; its builder is continued in BUILD"),
    )),
    **_prints("wo_done", ("3.8.5", "mark each order DONE as its report arrives")),
    **_checks("build_done", ("3.8.5 Log BUILD", "log BUILD when the wave is done, before INTEGRATE")),
    **_checks("scope",
              ("3.8.6", "no keep-out path, local id or path outside IN passes, and the repro guard passes")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.6 Judging", "whether a hit is the product's own text, and whether a path outside IN is an exception"),
    )),
    **_checks("deviation", ("3.8.6.1", "a CRITERION, CONTENT, CUT or stale-doc line is acted on before the next step")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.6.1 Acting", "amend, and continue the builder once the plan checks passed; a missing ignored file is a config gap"),
    )),
    **_checks("order_check_owed", ("3.8.6.2", "lane L, not a pattern task, sensitive and built upon: owed an order check")),
    **_checks("order_fix", ("3.8.6.2 Fix", "a HIGH or MEDIUM of the check goes to the same builder, once")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.6.2 LOW", "LOW notes stay in the file for the SPEC reviewer; a check is no review round"),
    )),
    **_checks("chain_forward", ("3.8.6.2 Not a wait", "the next order of a chain builds while the check runs")),
    **_checks("amend", ("3.8.7", "a BLOCKED report goes to the architect with every order not yet built")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.7 Amending", "apply the change to each later order it fits, or raise OUT-OF-ORDER-DECISION"),
    )),
    **_checks("chain_forward", ("3.8.8", "in a serial chain, fast-forward the task branch and start the next order")),
    **_checks("chain_rebase", ("3.8.8.1", "a late finding rebases the later orders and moves the task branch")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.8.1 Rebasing", "a conflict or a red run after the rebase is that builder's to settle"),
    )),
    **_prints("_prepare_fix", ("3.8.9", "before a later fix, make the worktree again or reset a stale branch")),
    **_prints("_fix_prompt", ("3.8.9 Fields", "a fix gets fold fixes, whether the PR is open")),
    **rules("AGENT", BUILD_MD, (
        ("3.8.9 Int tree", "pass the integration worktree to a builder in BUILD mode too"),
    )),
    **_prints("base_drift",
              ("3.9 Task paths", "create the task branch before a diff names it; the task's paths")),
    **_checks("base_drift",
              ("3.9 Base drift", "before the last integrate and a fix, fetch the base and judge the drift")),
    **rules("AGENT", INTEGRATE_MD, (
        ("3.9 Rebasing", "rebase onto a moved base that shares a path; the integrator takes a conflict"),
        ("3.9 What runs", "the affected tests, typecheck and lint on what is new; never a whole suite"),
        ("3.9 NONE", "a diff with no code is merged and runs no command, and the PR says so"),
        ("3.9 The PR names", "pr.md and the PR body name what did not run"),
        ("3.9 Integration worktree", "every integrator call gets the -int worktree; never switch Jorge's checkout"),
        ("3.9 Docs", "ADR numbers and indexes are the integrate's"),
        ("3.9 After the last wave", "check the PR size"),
    )),
    **_checks("repro_guard",
              ("3.9 Repro test after a rebase", "after a rebase the repro guard passes on the task branch")),
    **rules("AGENT", INTEGRATE_MD, (
        ("3.9 A failed repro guard", "run it at the old head; a reviewer says whether the test only follows the base"),
    )),
    **_prints("_call", ("3.9 Run it", "one tempo_integrate.py call, orders in dependency order, with its flags")),
    **_checks("_kind", ("3.9 WAVE", "WAVE before the last wave, LAST until one passes, then FIX")),
    **_prints("_options", ("3.9 Options", "docs, message and extra options of the call, after the dupes check")),
    **_checks("integrator", ("3.9 Its answer", "INTEGRATE: AGENT goes to the integrator")),
    **_checks("integrate_pass", ("3.9 RESULT PASS", "log a passed report")),
    **_checks("integrate_fail", ("3.9 IF FAIL", "a failed integrate returns the orders to BUILD")),
    **_checks("count_fail", ("3.9 Count the FAIL", "a failed integrate counts as a review round")),
    **_checks("loop_limit", ("3.9 LOOP-LIMIT", "past the limit, no REVIEW or QA on a red head")),
    **rules("AGENT", INTEGRATE_MD, (
        ("3.9 CI round", "inside a CI round the FAIL counts on the CI counter"),
        ("3.9 Order checks first", "no integrate while an order check of its chain is open"),
    )),
    **_checks("review_beside", ("3.9.1", "the review runs beside every integrate a REVIEW follows")),
    **rules("AGENT", INTEGRATE_MD, (
        ("3.9.1 Invariant", "nothing ships until integrate, review and QA passed on the same head"),
    )),
    **_checks("start_integrate",
              ("3.9.1.1", "merge only first; a conflict is the integrator's or an integrate FAIL")),
    **_prints("start_integrate", ("3.9.1.2", "record the overlap on the merged head")),
    **_prints("review_beside", ("3.9.1.3", "start the rest of the integrate and the review round together")),
    **rules("AGENT", INTEGRATE_MD, (
        ("3.9.1.4", "QA beside a running integrate gets its own tree, or waits for it"),
        ("3.9.1.5", "act on nothing from review or QA until the integrate is in"),
    )),
    **_checks("integrate_pass", ("3.9.1.6", "a PASS of the overlap's head is logged, then the review is routed")),
    **_checks("overlap_moved", ("3.9.1.6 Another head", "a result on another head moves the overlap first")),
    **_prints("integrate_fail", ("3.9.1.7", "on FAIL stop the agents, runs, services and the QA tree, then log")),
    **rules("REFUSE", "tempo_state.report_refuses",
            (("3.9.1.6 Refused", "a report of another head is not logged as PASS"),)),
    **_checks("start_integrate",
              ("3.9.1 Resume", "after a crash, start no second integrate beside a running one")),
    **_checks("scope", ("3.8.6 Again", "a fix or amendment with no new commit owes the scope check of the head again")),
    **_checks("_may_be_new", ("3.9 Report age", "a report older than the newest integrate run is not its result")),
    **_checks("_asked",
              ("3.9 Judgement void", "a later integrate run or an ended integrator voids the call for the integrator")),
    **_checks("_chain_only", ("3.8.8.1 Chain only", "the task branch moves only while it holds nothing but the chain")),
    **_checks("_prepare_fix", ("3.8.9 Keep branch", "a branch with commits the task branch lacks is not moved by -B")),
    **_checks("plan_call", ("3.7 Build checks", "each architect call has its plan checks before a builder starts")),
    **_checks("_open_plan", ("3.7 Open plan", "no builder step while the newest plan call is unjudged or returned")),
    **_checks("_low_notes", ("3.6 LOW notes", "the builders get a pre-check whose notes were not amended in")),
    **_checks("lane_limits", ("3.1.1.4", "after each integrate of the fast lane, check its limits before the review")),
    **rules("AGENT", INTEGRATE_MD, (
        ("3.1.1.4 LANE: S", "go on; write the reasons of a kept lane to lane.md"),
        ("3.1.1.4 LANE: M", "move to lane M, but for a lane Jorge set"),
    )),
}
