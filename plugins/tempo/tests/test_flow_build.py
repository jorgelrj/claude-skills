"""Tests for tempo_flow_build.py, the stage rules of BUILD and INTEGRATE: made-up states and facts, no store.

Run: python3 plugins/tempo/tests/run_tests.py test_flow_build
"""
import os
import re
import subprocess
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_facts  # noqa: E402
import tempo_flow_build as fb  # noqa: E402
import tempo_say  # noqa: E402

SKILL = "/plug/skills/orchestrator"
SCRIPTS = f"{SKILL}/scripts"
DIR = "/repo/.tempo/T-001"
BASE, TASK = "0" * 40, "f" * 40
HEAD = {f"WO-0{n}": str(n) * 40 for n in range(1, 5)}
SEVEN = {k: v[:7] for k, v in HEAD.items()}


def order(*depends, files=("src/a.py",)):
    return {"depends": [tuple(x) for x in depends], "files": list(files), "costly": False}


def built(k, in_task=False, start=BASE, head=None, **more):
    return {"head": head or HEAD[k], "start": start, "in_task": in_task, "outside": [], "keep_out": [],
            "local_ids": [], **more}


def stored(k, status="DONE", **more):
    n = k[3:]
    return {"status": status, "branch": f"tempo/x-wo-{n}", "worktree": f"/wt/T-001-wo-{n}", **more}


def builder(k, position, end="done", label="builder"):
    n = k[3:]
    out = f"report-{n}.md" if label == "builder" else f"preflight-{n}.md"
    return {"label": f"{label}-{n}", "output": f"{DIR}/{out}", "position": position,
            "end": position + 1 if end == "done" else end}


def agent(label, output):
    return {"label": label, "output": f"{DIR}/{output}", "prompt": ""}


def state(stage="BUILD", orders=None, judged=(), **more):
    return {"task": "T-001", "flow": "FEATURE", "lane": "M", "mode": "FULL", "stage": stage, "status": "RUNNING",
            "base_commit": BASE, "base_branch": "develop", "task_branch": "feat/x", "next": None, "agents": {},
            "counters": {"review": 0, "review_limit": 3}, "work_orders": orders or {},
            "judgements": {code: {"choice": choice, "why": "because", "at": ""} for code, choice in judged}, **more}


def passed(*keys):
    return [(f"scope:{k}@{SEVEN[k]}", "pass") for k in keys]


def facts(orders=None, git=None, task_head=TASK, **over):
    out = {
        "files": frozenset({"spec.md", "prompts/common.json"}), "card": {}, "repro": {}, "spec": {}, "split": [],
        "orders": {"WO-01": order()} if orders is None else orders, "reports": {}, "precheck": {}, "order_checks": {},
        "decided": {}, "judged": {}, "runs": [], "log": [], "holds": [], "fix_round": {},
        "limits": {"max_parallel_builders": 4, "order_check": True},
        "git": {"task_head": task_head, "orders": git or {}}, "integration": {}, "integrate_run": {},
        "sync_due": False,
        "names": {"repo": "/repo", "base_branch": "develop", "task_branch": "feat/x", "worktree_root": "/wt",
                  "cfg": "uv run /plug/config.py"},
        "dir": DIR, "label": "T-001", "claimed": False, "scripts": SCRIPTS, "skill": SKILL, "held": {}, "ready": []}
    out.update(over)
    return out


def build(s, f):
    return fb.STAGES["BUILD"](s, f)


def integrate(s, f):
    return fb.STAGES["INTEGRATE"](s, f)


def beside(s, f):
    return fb.BESIDE[s["stage"]](s, f)


def text(a):
    return "\n".join(a[1])


def report(result="PASS", *deviations):
    return {"result": result, "deviations": list(deviations)}


TWO = {"WO-01": order(), "WO-02": order()}
CHAIN = {"WO-01": order(), "WO-02": order(("WO-01", "start"))}


class Waves(unittest.TestCase):
    def test_a_start_dependency_opens_a_later_wave_and_an_order_one_does_not(self):
        orders = {"WO-01": order(), "WO-02": order(("WO-01", "order")), "WO-03": order(("WO-02", "start")),
                  "WO-04": order(("WO-03", "order"))}
        self.assertEqual(fb.waves(orders), {"WO-01": 0, "WO-02": 0, "WO-03": 1, "WO-04": 1})

    def test_a_cycle_and_a_slice_order_end(self):
        orders = {"WO-01": order(("WO-02", "start")), "WO-02": order(("WO-01", "start")), "S-1/WO-01": order()}
        self.assertEqual(sorted(fb.waves(orders)), ["WO-01", "WO-02"])


class Build(unittest.TestCase):
    def test_a_parallel_wave_starts_in_one_step_with_one_line_per_order(self):
        a = build(state(), facts(TWO, task_head=""))
        self.assertEqual(a[0], "AGENT wave")
        self.assertEqual(len(a[1]), 3)  # a line per order, then the rules to read
        for k, line in zip(("01", "02"), a[1]):
            for words in (f"uv run /plug/config.py names --repo /repo --branch feat/x --wo {int(k)}",
                          f"git -C /repo worktree add /wt/T-001-wo-{k} -b <branch> {BASE}",
                          f"uv run /plug/config.py setup --worktree /wt/T-001-wo-{k}",
                          f"tempo_state.py wo {DIR} WO-{k}", "--status ISSUED", "--role builder --mode BUILD",
                          f"--label builder-{k} --output report-{k}.md", f"--input {DIR}/wo-{k}.md",
                          f"--input {DIR}/spec.md"):
                self.assertIn(words, line)
        self.assertIn(f"agent {DIR} start builder-01=<id> builder-02=<id>", a[2])

    def test_an_order_dependency_is_in_the_same_wave(self):
        a = build(state(), facts({"WO-01": order(), "WO-02": order(("WO-01", "order"))}, task_head=""))
        self.assertEqual((a[0], len(a[1])), ("AGENT wave", 3))

    def test_a_start_dependency_waits_and_is_preflighted(self):
        a = build(state(), facts(CHAIN, task_head=""))
        self.assertEqual(len(a[1]), 3)
        self.assertIn("--mode BUILD --label builder-01", a[1][0])
        self.assertIn("--mode PREFLIGHT --label preflight-02 --output preflight-02.md", a[1][1])
        self.assertIn("'task branch=feat/x'", a[1][1])
        self.assertIn("--status BLOCKED", a[2])

    def test_preflight_stops_at_the_builder_limit_and_the_wave_does_not(self):
        a = build(state(), facts(CHAIN, task_head="", limits={"max_parallel_builders": 1, "order_check": True}))
        self.assertEqual(len(a[1]), 2)

    def test_an_unknown_builder_limit_changes_only_the_text(self):
        f = facts(CHAIN, task_head="", limits={"max_parallel_builders": None, "order_check": True})
        a = build(state(), f)
        self.assertEqual((a[0], len(a[1])), ("AGENT wave", 3))
        self.assertIn("limits.max_parallel_builders from the config", a[2])

    def test_a_bug_starts_its_first_wave_at_the_repro_commit(self):
        a = build(state(flow="BUG"), facts(task_head="", repro={"commit": "abc1234", "blob": "", "source": ""}))
        self.assertIn("-b <branch> abc1234", a[1][0])
        a = build(state(flow="BUG"), facts(task_head="", repro={}))
        self.assertEqual(a[0], "READ unplaced")

    def test_an_issued_order_with_no_builder_keeps_its_worktree(self):
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")})
        a = build(s, facts(git={"WO-01": built("WO-01")}, runs=[builder("WO-01", 1)]))
        self.assertEqual(a[0], "AGENT wave")
        self.assertNotIn("worktree add", a[1][0])
        self.assertIn("/wt/T-001-wo-01", a[1][0])

    def test_a_preflighted_order_continues_its_builder(self):
        s = state(orders={"WO-01": stored("WO-01")}, judged=passed("WO-01"))
        f = facts(CHAIN, git={"WO-01": built("WO-01", in_task=True)},
                  runs=[builder("WO-02", 1, label="preflight"), builder("WO-01", 3)])
        a = build(s, f)
        self.assertEqual(a[0], "AGENT wave")
        self.assertIn("--again", a[1][0])
        self.assertIn("-b <branch> feat/x", a[1][0])

    def test_a_relative_worktree_root_is_under_the_repo(self):
        names = facts()["names"] | {"worktree_root": ".tempo/worktrees"}
        line = build(state(), facts(task_head="", names=names))[1][0]
        self.assertIn("worktree add /repo/.tempo/worktrees/T-001-wo-01 ", line)
        self.assertIn("--field worktree=/repo/.tempo/worktrees/T-001-wo-01", line)

    def test_no_order_asks_the_architect(self):
        a = build(state(), facts({}))
        self.assertEqual(a[0], "AGENT architect")
        self.assertIn("--mode HANDOFF", text(a))

    def test_a_report_with_no_done_status_is_recorded(self):
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")})
        a = build(s, facts(reports={"WO-01": report()}, runs=[builder("WO-01", 1)]))
        self.assertEqual(a[0], "RUN wo-done")
        self.assertIn(f"tempo_state.py wo {DIR} WO-01 --status DONE", a[2])

    def test_a_blocked_report_goes_to_the_architect_then_is_rebuilt(self):
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")})
        f = facts(reports={"WO-01": report("BLOCKED")}, git={"WO-01": built("WO-01")}, runs=[builder("WO-01", 1)])
        a = build(s, f)
        self.assertEqual(a[0], "AGENT amend")
        self.assertIn("--role architect --mode AMEND", text(a))
        f["runs"].append({"label": "architect", "output": f"{DIR}/spec.md", "position": 4, "end": 5})
        self.assertEqual(build(s, f)[0], "JUDGE plan")
        s["judgements"]["plan:1"] = {"choice": "ok", "why": "w", "at": ""}
        self.assertEqual(build(s, f)[0], "AGENT wave")

    def test_a_blocked_preflight_goes_to_the_architect(self):
        s = state(orders={"WO-02": {"status": "BLOCKED"}})
        a = build(s, facts(CHAIN, runs=[builder("WO-02", 1, label="preflight")]))
        self.assertEqual(a[0], "AGENT amend")

    def test_the_scope_check_lists_what_it_found(self):
        s = state(orders={"WO-01": stored("WO-01")})
        g = built("WO-01", outside=["x/y.py"], keep_out=["node_modules/a"], local_ids=["src/a.py:3: # WO-01"])
        a = build(s, facts(git={"WO-01": g}, runs=[builder("WO-01", 1)]))
        self.assertEqual(a[0], "JUDGE scope")
        for words in ("x/y.py", "node_modules/a", "src/a.py:3: # WO-01", "references/build.md"):
            self.assertIn(words, text(a))
        self.assertIn(f"judge {DIR} scope:WO-01@{SEVEN['WO-01']} <pass|fix|amend>", a[2])

    def test_the_bug_scope_check_holds_the_repro_guard(self):
        s = state(flow="BUG", orders={"WO-01": stored("WO-01")})
        repro = {"commit": "abc", "file": "t/test_a.py", "name": "test_it", "source": "s1",
                 "blob": "b1 (from Commit)"}
        a = build(s, facts(git={"WO-01": built("WO-01")}, repro=repro))
        self.assertIn(f"{SCRIPTS}/tempo_repro.py check --repo /repo --ref tempo/x-wo-01 --file t/test_a.py "
                      "--name test_it --source-hash s1 --blob b1`", text(a))

    def test_a_scope_judged_fix_or_amend_is_carried_out(self):
        for choice, action in (("fix", "AGENT fix"), ("amend", "AGENT amend")):
            s = state(orders={"WO-01": stored("WO-01")}, judged=[(f"scope:WO-01@{SEVEN['WO-01']}", choice)])
            f = facts(git={"WO-01": built("WO-01")}, runs=[builder("WO-01", 1)],
                      judged={f"scope:WO-01@{SEVEN['WO-01']}": 3})
            self.assertEqual(build(s, f)[0], action)
        f["runs"].append({"label": "architect", "output": f"{DIR}/spec.md", "position": 4, "end": 5})
        s["judgements"]["plan:1"] = {"choice": "ok", "why": "w", "at": ""}
        self.assertEqual(build(s, f)[0], "AGENT fix")

    def test_a_deviation_and_a_stale_doc_are_judged(self):
        s = state(orders={"WO-01": stored("WO-01")}, judged=passed("WO-01"))
        for line in (("CUT", "part of a step"), ("MECHANICAL", "doc a.md now stale: the flag")):
            a = build(s, facts(git={"WO-01": built("WO-01")}, reports={"WO-01": report("PASS", line)}))
            self.assertEqual(a[0], "JUDGE deviation", line)
            self.assertIn(line[1], text(a))
            self.assertIn(f"deviation:WO-01@{SEVEN['WO-01']} <none|amended|fixed>", a[2])
        a = build(s, facts(git={"WO-01": built("WO-01")},
                           reports={"WO-01": report("PASS", ("MECHANICAL", "a file name"))}))
        self.assertEqual(a[0], "RUN build-done")

    def lane_l(self, check=None, **over):
        more = {} if check is None else {"check": check}
        s = state(lane="L", orders={"WO-01": stored("WO-01", **more)}, judged=passed("WO-01"))
        return s, facts(CHAIN, git={"WO-01": built("WO-01")}, **{"runs": [builder("WO-01", 1)], **over})

    def test_an_order_check_is_marked_then_run_then_fixed(self):
        s, f = self.lane_l()
        a = build(s, f)
        self.assertEqual(a[0], "RUN order-check-owed")
        self.assertIn(f"tempo_sensitive.py --repo /repo --base {BASE} --head {HEAD['WO-01']}", text(a))
        self.assertIn("--check <owed|no>", a[2])
        s, f = self.lane_l("owed")
        a = build(s, f)
        self.assertEqual(a[0], "AGENT order-check")
        self.assertIn("--label reviewer-order-01 --output review/order-01.md", text(a))
        self.assertIn("lens=ORDER", text(a))
        check = {"label": "reviewer-order-01", "output": f"{DIR}/review/order-01.md", "position": 4, "end": 5}
        s, f = self.lane_l("owed", order_checks={"WO-01": {"blocking": 1}}, runs=[builder("WO-01", 1), check])
        a = build(s, f)
        self.assertEqual(a[0], "AGENT order-fix")
        self.assertIn("--mode FIX", text(a))
        self.assertIn(f"--input {DIR}/review/order-01.md", text(a))
        f["runs"].append(builder("WO-01", 7))
        self.assertEqual(build(s, f)[0], "RUN chain-forward")

    def test_an_unknown_order_check_counts_as_on_and_a_pattern_task_owes_none(self):
        s, f = self.lane_l(limits={"max_parallel_builders": 4, "order_check": None})
        self.assertEqual(build(s, f)[0], "RUN order-check-owed")
        s["pattern"] = True
        self.assertEqual(build(s, f)[0], "RUN chain-forward")

    def test_a_chain_is_forwarded_and_the_check_does_not_hold_it_back(self):
        s = state(orders={"WO-01": stored("WO-01")}, judged=passed("WO-01"))
        f = facts(CHAIN, git={"WO-01": built("WO-01")})
        a = build(s, f)
        self.assertEqual(a[0], "RUN chain-forward")
        self.assertIn("git -C /wt/T-001-int merge --ff-only tempo/x-wo-01", text(a))
        self.assertIn("git -C /repo fetch . tempo/x-wo-01:feat/x", text(a))
        s, f = self.lane_l("owed")
        s["agents"] = {"x": agent("reviewer-order-01", "review/order-01.md")}
        self.assertEqual(beside(s, f)[0], "RUN chain-forward")

    def late(self, **later):
        s = state(lane="L", orders={"WO-01": stored("WO-01", check="owed"), "WO-02": stored("WO-02", check="no")},
                  judged=passed("WO-01", "WO-02"))
        check = {"label": "reviewer-order-01", "output": f"{DIR}/review/order-01.md", "position": 6, "end": 7}
        git = {"WO-01": built("WO-01"), "WO-02": built("WO-02", start="9" * 40)}
        return s, facts(CHAIN, git=git, order_checks={"WO-01": {"blocking": 2}},
                        runs=[builder("WO-01", 1), builder("WO-02", 3), check], **later)

    def test_a_late_finding_is_fixed_before_the_chain_is_rebased(self):
        s, f = self.late()
        self.assertEqual(build(s, f)[0], "AGENT order-fix")
        f["runs"].append(builder("WO-01", 9))
        a = build(s, f)
        self.assertEqual(a[0], "RUN chain-rebase")
        self.assertIn("git -C /wt/T-001-wo-02 rebase --fork-point --onto tempo/x-wo-01 tempo/x-wo-01", text(a))
        self.assertIn("8.1", text(a))

    def test_the_printed_rebase_of_a_chain_of_three_keeps_every_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "repo"
            env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b.c", "GIT_COMMITTER_NAME": "a",
                   "GIT_COMMITTER_EMAIL": "a@b.c", "GIT_CONFIG_GLOBAL": os.devnull}

            def git(*args, where=repo):
                return subprocess.run(["git", "-C", str(where), *args], env=env, check=True, capture_output=True,
                                      text=True).stdout.strip()

            def commit(where, name):
                (where / name).write_text(name)
                git("add", name, where=where)
                git("commit", "-qm", name, where=where)
                return git("rev-parse", "HEAD", where=where)

            repo.mkdir()
            git("init", "-q", "-b", "main")
            base = commit(repo, "base")
            trees, heads, below = {}, {}, "main"
            for n in (1, 2, 3):
                k = f"WO-0{n}"
                trees[k] = repo.parent / f"wo-{n}"
                git("worktree", "add", "-q", str(trees[k]), "-b", f"tempo/x-wo-0{n}", below)
                heads[k], below = commit(trees[k], f"f{n}"), f"tempo/x-wo-0{n}"
            git("worktree", "add", "-q", str(repo.parent / "T-001-int"), "-b", "feat/x", "tempo/x-wo-02")
            fixed = commit(trees["WO-01"], "fix1")
            three = {**CHAIN, "WO-03": order(("WO-02", "start"))}
            s = state(lane="L", judged=[(f"scope:{k}@{v[:7]}", "pass") for k, v in {**heads, "WO-01": fixed}.items()],
                      orders={k: stored(k, check="owed" if k == "WO-01" else "no", worktree=str(trees[k]))
                              for k in three})
            git_facts = {"WO-01": built("WO-01", head=fixed, start=base),
                         "WO-02": built("WO-02", head=heads["WO-02"], start=heads["WO-02"], in_task=True),
                         "WO-03": built("WO-03", head=heads["WO-03"], start=heads["WO-02"])}
            check = {"label": "reviewer-order-01", "output": f"{DIR}/review/order-01.md", "position": 6, "end": 7}
            names = facts()["names"] | {"repo": str(repo), "worktree_root": str(repo.parent)}
            a = build(s, facts(three, git=git_facts, names=names, order_checks={"WO-01": {"blocking": 1}},
                               runs=[builder("WO-01", 1), check, builder("WO-01", 9)]))
            self.assertEqual(a[0], "RUN chain-rebase")
            for command in re.findall(r"`(git [^`]* rebase [^`]*)`", text(a)) * 2:  # twice: a killed session asks again
                subprocess.run(command, shell=True, env=env, check=True, capture_output=True)
            last = re.search(r"`git -C \S+ reset --hard (\S+)`", text(a)).group(1)
            git("reset", "-q", "--hard", last, where=repo.parent / "T-001-int")
            self.assertEqual(sorted(git("log", "--format=%s", "feat/x").split()),
                             ["base", "f1", "f2", "f3", "fix1"])

    def test_a_check_asked_after_the_forward_starts_before_the_order(self):
        s = state(lane="L", orders={"WO-01": stored("WO-01", check="owed")}, judged=passed("WO-01"))
        forwarded = built("WO-01", in_task=True, start=HEAD["WO-01"])
        a = build(s, facts(CHAIN, git={"WO-01": forwarded}, runs=[builder("WO-01", 1)]))
        self.assertEqual(a[0], "AGENT order-check")
        self.assertIn(f"start={BASE}", text(a))
        three = {**CHAIN, "WO-03": order(("WO-02", "start"))}
        s["work_orders"] = {"WO-01": stored("WO-01", check="no"), "WO-02": stored("WO-02", check="owed")}
        s["judgements"] = state(judged=passed("WO-01", "WO-02"))["judgements"]
        git = {"WO-01": built("WO-01", in_task=True, start=HEAD["WO-01"]),
               "WO-02": built("WO-02", in_task=True, start=HEAD["WO-02"])}
        a = build(s, facts(three, git=git, runs=[builder("WO-01", 1), builder("WO-02", 3)]))
        self.assertEqual(a[0], "AGENT order-check")
        self.assertIn(f"start={HEAD['WO-01']}", text(a))

    def test_no_further_order_of_the_chain_starts_while_a_finding_is_open(self):
        s = state(lane="L", orders={"WO-01": stored("WO-01", check="owed")}, judged=passed("WO-01"),
                  agents={"x": agent("builder-01", "report-01.md")})
        f = facts(CHAIN, git={"WO-01": built("WO-01", in_task=True)}, order_checks={"WO-01": {"blocking": 1}},
                  runs=[builder("WO-01", 1), {"label": "reviewer-order-01", "end": 4, "position": 3,
                                             "output": f"{DIR}/review/order-01.md"},
                        builder("WO-01", 5, end=None)])
        self.assertIsNone(beside(s, f))

    def test_beside_a_builder_the_other_order_of_the_wave_starts_and_a_done_one_is_checked(self):
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")}, agents={"x": agent("builder-01", "report-01.md")})
        a = beside(s, facts(TWO, task_head=""))
        self.assertEqual((a[0], len(a[1])), ("AGENT wave", 2))
        self.assertIn("builder-02", a[1][0])
        s["work_orders"]["WO-02"] = stored("WO-02")
        self.assertEqual(beside(s, facts(TWO, git={"WO-02": built("WO-02")}))[0], "JUDGE scope")

    def test_beside_a_chain_a_later_order_is_preflighted(self):
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")}, agents={"x": agent("builder-01", "report-01.md")})
        a = beside(s, facts(CHAIN, task_head=""))
        self.assertEqual(a[0], "AGENT preflight")
        self.assertIn("preflight-02", a[1][0])

    def test_beside_nothing_is_owed_and_an_unknown_fact_waits(self):
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")}, agents={"x": agent("builder-01", "report-01.md")})
        self.assertIsNone(beside(s, facts()))
        self.assertIsNone(beside(s, facts(git=None) | {"git": None}))

    def test_build_done_moves_to_integrate(self):
        s = state(orders={k: stored(k) for k in TWO}, judged=passed("WO-01", "WO-02"))
        a = build(s, facts(TWO, git={k: built(k) for k in TWO}))
        self.assertEqual(a[0], "RUN build-done")
        self.assertIn(f"tempo_state.py log {DIR} BUILD report-02.md PASS --to INTEGRATE", a[2])

    def round(self, source, small=True, runs=(), **more):
        s = state(orders={"WO-01": stored("WO-01")}, judged=passed("WO-01"), **more)
        fr = {"source": source, "file": "findings-r1.md", "position": 10,
              "orders": {"WO-01": {"small": small, "what": ["F-1: a thing"]}}}
        f = facts(git={"WO-01": built("WO-01", in_task=True)}, fix_round=fr,
                  log=[{"stage": "INTEGRATE", "result": "PASS", "to": "REVIEW", "position": 5,
                        "artifact": "integration.md"}], runs=[builder("WO-01", 1), *runs])
        return s, f

    def test_an_integrate_fail_is_counted_then_fixed(self):
        s, f = self.round("INTEGRATE")
        a = build(s, f)
        self.assertEqual(a[0], "RUN count-fail")
        self.assertIn(f"tempo_state.py bump {DIR} review --hold", a[2])
        f["holds"] = [11]
        a = build(s, f)
        self.assertEqual(a[0], "AGENT fix")
        for words in ("--mode FIX", "--label builder-01", "F-1: a thing", f"--input {DIR}/findings-r1.md",
                      "'fold fixes=<git.fold_fixes>'", "'PR open=no'", "/wt/T-001-wo-01"):
            self.assertIn(words, text(a))
        self.assertNotIn("reset --hard", text(a))

    def test_a_count_past_the_limit_asks_jorge(self):
        s, f = self.round("INTEGRATE", counters={"review": 4, "review_limit": 3})
        f["holds"] = [11]
        self.assertEqual(build(s, f)[0], "ASK loop-limit")
        f["decided"] = {"LOOP-LIMIT": {"position": 12, "by": "jorge"}}
        self.assertEqual(build(s, f)[0], "AGENT fix")

    def test_a_small_review_fix_needs_no_architect(self):
        s, f = self.round("REVIEW")
        self.assertEqual(build(s, f)[0], "AGENT fix")

    def test_the_fix_round_reads_every_file_of_the_round(self):
        both = ["findings-qa-0.md", "findings-r3.md"]
        for files, named in ((both, both), (both[:1], both[:1]), (None, ["findings-r1.md"])):
            for small, action in ((False, "AGENT amend-findings"), (True, "AGENT fix")):
                s, f = self.round("REVIEW", small)
                if files is not None:
                    f["fix_round"].update(file=files[0], files=files)
                a = build(s, f)
                self.assertEqual(a[0], action, files)
                self.assertEqual(re.findall(r"--input \S*/(findings-[\w-]+\.md)", text(a)), named, (action, files))

    def test_a_large_review_fix_and_a_qa_failure_are_amended_first(self):
        for source, small in (("REVIEW", False), ("QA", True), ("QA", False)):
            s, f = self.round(source, small)
            a = build(s, f)
            self.assertEqual(a[0], "AGENT amend-findings", source)
            self.assertIn("--mode AMEND", text(a))
            self.assertIn(f"read {SKILL}/references/review.md, 3.10.5.3", text(a))
            self.assertNotIn("build.md", text(a))
            f["runs"].append({"label": "architect", "output": f"{DIR}/spec.md", "position": 11, "end": 12})
            s["judgements"]["plan:1"] = {"choice": "ok", "why": "w", "at": ""}
            self.assertEqual(build(s, f)[0], "AGENT fix", source)

    def test_a_round_is_never_done_while_a_fix_is_not_built(self):
        s, f = self.round("REVIEW", runs=[builder("WO-01", 11, end=None)])
        self.assertNotEqual(build(s, f)[0], "RUN build-done")
        s, f = self.round("REVIEW", runs=[builder("WO-01", 11)])
        f["git"]["orders"]["WO-01"] = built("WO-01")
        s["judgements"] = {}
        self.assertEqual(build(s, f)[0], "JUDGE scope")
        s["judgements"] = {f"scope:WO-01@{SEVEN['WO-01']}": {"choice": "pass", "why": "", "at": ""}}
        self.assertEqual(build(s, f)[0], "RUN build-done")

    def test_a_branch_that_left_the_task_branch_is_reset_and_a_gone_one_made_again(self):
        s, f = self.round("REVIEW")
        f["git"]["orders"]["WO-01"] = built("WO-01", in_task=False)
        self.assertIn("git -C /wt/T-001-wo-01 reset --hard feat/x", text(build(s, f)))
        f["git"]["orders"] = {}
        self.assertIn("worktree add /wt/T-001-wo-01 -B tempo/x-wo-01 feat/x", text(build(s, f)))

    def test_no_later_wave_starts_on_a_red_task_branch(self):
        s, f = self.round("INTEGRATE", runs=[builder("WO-01", 11, end=None)])
        s["agents"] = {"x": agent("builder-01", "report-01.md")}
        f["orders"], f["holds"] = CHAIN, [11]
        self.assertNotIn("builder-02", "\n".join((beside(s, f) or ("", []))[1]))  # a preflight reads, no more
        s["agents"], f["runs"][-1] = {}, builder("WO-01", 11)
        self.assertEqual(build(s, f)[0], "RUN build-done")  # a fix with no commit is integrated again first

    def test_an_order_the_failed_integrate_did_not_merge_is_not_reset(self):
        s, f = self.round("INTEGRATE")
        f["holds"] = [11]
        f["log"] = [{"stage": "INTEGRATE", "result": "FAIL", "to": "BUILD", "position": 10,
                     "artifact": "integration.md"}]
        f["git"]["orders"]["WO-01"] = built("WO-01", in_task=False)
        a = build(s, f)
        self.assertEqual(a[0], "AGENT fix")
        self.assertNotIn("reset --hard", text(a))

    def test_a_reopened_task_is_unplaced(self):
        s, f = self.round("REOPEN")
        f["fix_round"]["orders"] = None
        a = build(s, f)
        self.assertEqual(a[0], "READ unplaced")
        self.assertIn("references/pr-changes.md", text(a))


def report_file(d, name, head, result="PASS", run=""):
    """A report as tempo_integrate.py writes it for a change with no code (or, with `run`, with one run)."""
    (d / name).write_text("\n".join([
        "# Integration Report: T-001", "Inputs: NIL · Issued by: tempo_integrate.py", "", "## 1 Branch",
        "- Integration branch: feat/x", f"- Base: develop at {BASE}", f"- Head: {head}", f"- Tested since: {BASE}",
        "", "## 4 Verification", "- Bars: NONE: no code paths (docs only)",
        run or "- NIL: no command runs on a diff with no code", "", "## 5 Result", result, "",
        "## 6 Returned to build", "- NIL", ""]), encoding="utf-8")


class Integrate(unittest.TestCase):
    def setUp(self):
        self.s = state("INTEGRATE", orders={"WO-01": stored("WO-01")})
        self.positions = {}

    def facts(self, **over):
        over.setdefault("git", {"WO-01": built("WO-01")})
        over.setdefault("runs", [builder("WO-01", 1)])
        over.setdefault("judged", self.positions)
        return facts(**over)

    def judge(self, code, choice="none", at=9):
        self.positions[code] = at
        self.s["judgements"][code] = {"choice": choice, "why": "w", "at": ""}

    def drifted(self):
        self.judge(f"drift:{SEVEN['WO-01']}")

    def run_(self, status, position=8, started=0.0):
        return {"id": "r7", "status": status, "position": position, "started": started}

    def result(self, result="PASS", head=TASK, returned=(), at=1000.0):
        return {"file": "integration.md", "result": result, "head": head, "returned": list(returned), "at": at}

    def merged(self, **over):
        return self.facts(git={"WO-01": built("WO-01", in_task=True)}, **over)

    def stale(self, result="FAIL", at=100.0, started=200.0, position=14, **over):
        over.setdefault("integration", self.result(result, at=at))
        return self.merged(integrate_run=self.run_("ended", position, started), runs=[builder("WO-01", 12)], **over)

    def test_an_older_report_of_the_same_head_is_not_the_result_of_the_new_run(self):
        self.drifted()
        self.assertEqual(integrate(self.s, self.stale(position=8, started=90.0))[0], "RUN merge")
        self.assertEqual(integrate(self.s, self.stale())[0], "RUN merge")  # the merge-only run ended
        self.s["overlap"] = {"head": TASK}
        self.assertEqual(integrate(self.s, self.stale())[0], "AGENT review-beside")

    def test_a_new_report_of_the_same_head_is_taken(self):
        self.drifted()
        self.s["overlap"] = {"head": TASK}
        self.assertEqual(integrate(self.s, self.stale(at=201.0))[0], "RUN integrate-fail")

    def test_an_unknown_start_or_report_time_is_unplaced(self):
        self.drifted()
        self.s["overlap"] = {"head": TASK}
        a = integrate(self.s, self.stale(started=None))
        self.assertEqual(a[0], "READ unplaced")
        self.assertIn("integrate_run.started", a[3])
        self.assertEqual(integrate(self.s, self.stale(at=None))[0], "READ unplaced")

    def test_a_judgement_of_an_earlier_round_on_the_same_head_is_void(self):
        code = f"integrate:{SEVEN['WO-01']}"
        self.drifted()
        self.judge(code, "agent")
        a = integrate(self.s, self.facts(integrate_run=self.run_("ended", 8), judged={code: 5}))
        self.assertNotEqual(a[0], "AGENT integrator")
        a = integrate(self.s, self.facts(integrate_run=self.run_("ended", 8), judged={code: 9}))
        self.assertEqual(a[0], "AGENT integrator")

    def test_an_integrator_under_another_label_is_known_by_its_output(self):
        self.drifted()
        self.s["overlap"] = {"head": TASK}
        self.judge(f"integrate:{TASK[:7]}", "agent")
        for output in ("integration.md", "integration-docs-1.md"):
            self.s["agents"] = {"ag": agent("integrator", output)}
            flying = self.merged(integration=self.result("PASS"), integrate_run=self.run_("ended"))
            answer = integrate(self.s, flying)
            self.assertNotIn(answer and answer[0], ("AGENT integrator", "RUN integrate", "RUN integrate-pass"), output)
        self.s["agents"] = {}
        for label, output in (("integrator", "integration.md"), ("merge", "integration-docs-2.md"),
                              ("integrator-merge", "other.md")):
            ran = {"label": label, "output": f"{DIR}/{output}", "position": 9, "end": 10}
            done = self.merged(integration=self.result("PASS"), integrate_run=self.run_("ended"),
                               runs=[builder("WO-01", 1), ran])
            self.assertEqual(integrate(self.s, done)[0], "RUN integrate-pass", label)

    def test_with_no_integrate_run_an_integrator_after_the_last_build_counts(self):
        self.drifted()
        self.judge(f"integrate:{SEVEN['WO-01']}", "agent", at=3)
        ran = {"label": "integrator", "output": f"{DIR}/integration.md", "position": 4, "end": 5}
        a = integrate(self.s, self.facts(runs=[builder("WO-01", 1), ran]))
        self.assertEqual(a[0], "RUN merge")

    def test_an_integrator_that_ended_before_the_integrate_run_leaves_the_step_owed(self):
        self.drifted()
        self.judge(f"integrate:{SEVEN['WO-01']}", "agent")
        ran = {"label": "integrator", "output": f"{DIR}/integration.md", "position": 4, "end": 5}
        a = integrate(self.s, self.facts(integrate_run=self.run_("ended"), runs=[builder("WO-01", 1), ran]))
        self.assertEqual(a[0], "AGENT integrator")

    def test_an_old_report_is_not_the_result_of_a_run_that_merged_nothing(self):
        self.drifted()
        for result in ("PASS", "FAIL"):
            old = self.facts(integration=self.result(result, returned=["WO-01: a test"] if result == "FAIL" else ()),
                             integrate_run=self.run_("ended"))
            self.assertEqual(integrate(self.s, old)[0], "RUN merge", result)
        self.judge(f"integrate:{SEVEN['WO-01']}", "agent")
        self.assertEqual(integrate(self.s, old)[0], "AGENT integrator")

    def test_an_old_report_is_not_the_result_of_a_dead_run_or_of_an_asked_integrator(self):
        self.drifted()
        report = self.result("FAIL")
        dead = self.merged(integration=report, integrate_run=self.run_("dead"))
        self.assertEqual(integrate(self.s, dead)[0], "RUN merge")
        self.judge(f"integrate:{SEVEN['WO-01']}", "agent")
        asked = self.merged(integration=report, integrate_run=self.run_("ended"))
        self.assertEqual(integrate(self.s, asked)[0], "AGENT integrator")

    def test_an_order_the_integrator_returned_unmerged_is_a_fail(self):
        ran = {"label": f"integrator-{SEVEN['WO-01']}", "output": f"{DIR}/integration.md", "position": 4, "end": 5}
        a = integrate(self.s, self.facts(integration=self.result("FAIL", returned=["WO-01: conflict in a.py"]),
                                         integrate_run=self.run_("ended"), runs=[builder("WO-01", 1), ran]))
        self.assertEqual(a[0], "RUN integrate-fail")

    def test_base_drift_prints_the_rebase_call(self):
        a = integrate(self.s, self.facts())
        line = next(x for x in a[1] if "--kind REBASE" in x)
        for words in ("tempo_run.py", "tempo_integrate.py", "--kind REBASE --onto origin/develop",
                      f"--base {BASE}", "--order WO-01=tempo/x-wo-01"):
            self.assertIn(words, line)

    def test_base_drift_comes_first(self):
        a = integrate(self.s, self.facts())
        self.assertEqual(a[0], "RUN base-drift")
        self.assertIn("git -C /repo fetch origin develop", text(a))
        self.assertIn(f"judge {DIR} drift:{SEVEN['WO-01']} <none|rebased|skipped>", a[2])

    def test_with_no_task_branch_drift_creates_it_first(self):
        a = integrate(self.s, self.facts(task_head=""))
        self.assertIn(f"git -C /repo branch feat/x {BASE}", a[1][0])
        self.s["flow"] = "BUG"
        a = integrate(self.s, self.facts(task_head="", repro={"commit": "abc1234"}))
        self.assertIn("git -C /repo branch feat/x abc1234", a[1][0])

    def test_a_wave_has_no_drift_and_no_overlap(self):
        orders = {"WO-01": order(), "WO-02": order(("WO-01", "start"))}
        a = integrate(self.s, self.facts(orders=orders))
        self.assertEqual(a[0], "RUN integrate")
        for words in ("--kind WAVE", "--order WO-01=tempo/x-wo-01", "--label integrate", "--in /repo",
                      "--cfg 'uv run /plug/config.py'", "--worktree /wt/T-001-int", "--task-branch feat/x",
                      f"--base {BASE}", "--base-branch develop"):
            self.assertIn(words, text(a))
        self.assertNotIn("--merge-only", text(a))

    def test_the_last_integrate_merges_first(self):
        self.drifted()
        a = integrate(self.s, self.facts())
        self.assertEqual(a[0], "RUN merge")
        self.assertIn("--kind LAST", text(a))
        self.assertIn("--merge-only", text(a))
        self.assertIn(f"overlap {DIR} --head <H>", a[2])

    def test_after_a_pass_moved_to_review_it_is_a_fix(self):
        self.drifted()
        log = [{"stage": "INTEGRATE", "result": "PASS", "to": "REVIEW", "position": 0, "artifact": "integration.md"}]
        self.assertIn("--kind FIX", text(integrate(self.s, self.facts(log=log))))

    def test_orders_are_in_dependency_order_with_the_bug_and_critical_flags(self):
        orders = {"WO-01": order(("WO-02", "order")), "WO-02": order()}
        s = state("INTEGRATE", orders={k: stored(k) for k in orders}, flow="BUG", critical=True,
                  judged=[(f"drift:{SEVEN['WO-01']}", "none")])
        a = integrate(s, facts(orders, git={k: built(k) for k in orders}, task_head="",
                               repro={"commit": "abc1234", "file": "t/test_a.py"}))
        self.assertIn("--order WO-02=tempo/x-wo-02 --order WO-01=tempo/x-wo-01", text(a))
        self.assertIn("--start abc1234 --repro t/test_a.py --critical", text(a))

    def test_a_rebased_bug_runs_the_repro_guard(self):
        self.s["flow"] = "BUG"
        self.judge(f"drift:{SEVEN['WO-01']}", "rebased")
        repro = {"commit": "abc", "file": "t/test_a.py", "name": "test_it", "source": "", "blob": "b1"}
        a = integrate(self.s, self.facts(repro=repro))
        self.assertEqual(a[0], "RUN repro-guard")
        self.assertIn("tempo_repro.py check --repo /repo --ref feat/x", text(a))
        self.judge(f"repro-guard:{SEVEN['WO-01']}", "fail")
        self.assertEqual(integrate(self.s, self.facts(repro=repro))[0], "RUN repro-guard")
        self.judge(f"repro-guard:{SEVEN['WO-01']}", "pass")
        self.assertEqual(integrate(self.s, self.facts(repro=repro))[0], "RUN merge")

    def test_the_review_runs_beside_an_overlap_with_no_round(self):
        self.s["overlap"] = {"head": TASK, "files": {}, "took": None}
        a = integrate(self.s, self.facts(integrate_run=self.run_("ended", 3)))
        self.assertEqual(a[0], "AGENT review-beside")
        for words in ("references/review.md (3.10)", f"tempo_state.py bump {DIR} review", "--max 5", "--kind LAST"):
            self.assertIn(words, text(a))
        self.assertNotIn("--merge-only", text(a))

    def test_a_run_that_goes_on_is_waited_for(self):
        self.s["overlap"] = {"head": TASK, "files": {}, "took": "new"}
        f = self.facts(integrate_run=self.run_("running"), integration=self.result())
        a = integrate(self.s, f)
        self.assertEqual(a[0], "RUN integrate-wait")
        self.assertIn(f"tempo_run.py --task {DIR} wait r7", text(a))

    def test_a_dead_run_is_started_again(self):
        self.s["overlap"] = {"head": TASK, "files": {}, "took": "new"}
        a = integrate(self.s, self.facts(integrate_run=self.run_("dead")))
        self.assertEqual(a[0], "RUN integrate")
        self.assertIn("--max 5", text(a))
        self.assertIn("--in /wt/T-001-int", text(a))

    def test_a_judged_agent_gets_the_integrator_once(self):
        self.drifted()
        self.judge(f"integrate:{SEVEN['WO-01']}", "agent", at=3.5)
        a = integrate(self.s, self.facts(integrate_run=self.run_("ended", 3)))
        self.assertEqual(a[0], "AGENT integrator")
        self.assertIn(f"--role integrator --mode MERGE --label integrator-{SEVEN['WO-01']}", text(a))
        ran = {"label": f"integrator-{SEVEN['WO-01']}", "output": f"{DIR}/integration.md", "position": 4, "end": 5}
        a = integrate(self.s, self.facts(runs=[builder("WO-01", 1), ran]))
        self.assertEqual(a[0], "RUN merge")

    def test_a_stale_report_is_not_taken(self):
        self.drifted()
        stale = self.facts(integration=self.result(head="e" * 40), integrate_run=self.run_("ended"))
        self.assertEqual(integrate(self.s, stale)[0], "RUN merge")
        before = self.facts(integration=self.result(), integrate_run=self.run_("ended", 0))
        self.assertEqual(integrate(self.s, before)[0], "RUN merge")
        self.s["overlap"] = {"head": "d" * 40, "files": {}, "took": "new"}
        self.assertEqual(integrate(self.s, stale)[0], "RUN integrate")

    def test_a_pass_of_the_overlap_head_is_logged(self):
        self.s["overlap"] = {"head": TASK[:12], "files": {}, "took": "new"}
        a = integrate(self.s, self.merged(integration=self.result(), integrate_run=self.run_("ended")))
        self.assertEqual(a[0], "RUN integrate-pass")
        self.assertIn(f"log {DIR} INTEGRATE integration.md PASS --to REVIEW", a[2])

    def test_a_pass_on_another_head_moves_the_overlap_first(self):
        self.s["overlap"] = {"head": "d" * 40, "files": {}, "took": "new"}
        a = integrate(self.s, self.merged(integration=self.result(), integrate_run=self.run_("ended")))
        self.assertEqual(a[0], "RUN overlap")
        self.assertIn(f"overlap {DIR} --head {TASK}", a[2])

    def test_a_wave_pass_goes_back_to_build(self):
        orders = {"WO-01": order(), "WO-02": order(("WO-01", "start"))}
        a = integrate(self.s, self.merged(orders=orders, integration=self.result(), integrate_run=self.run_("ended")))
        self.assertIn(f"log {DIR} INTEGRATE integration.md PASS --to BUILD", a[2])

    def test_a_docs_only_fix_is_read_from_its_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_file(Path(tmp), "integration-docs-1.md", TASK)
            got = tempo_facts._integration(Path(tmp))
        a = integrate(self.s, self.merged(integration=got, integrate_run=self.run_("ended")))
        self.assertEqual(a[0], "RUN integrate-pass")
        self.assertIn("INTEGRATE integration-docs-1.md PASS", a[2])

    def test_a_fail_stops_what_runs_then_logs(self):
        self.s["overlap"] = {"head": TASK, "files": {}, "took": "new"}
        self.s["agents"] = {"ag1": agent("reviewer-spec", "review/spec-r1.md")}
        f = self.merged(integration=self.result("FAIL"), integrate_run=self.run_("ended"))
        for a in (integrate(self.s, f), beside(self.s, f)):
            self.assertEqual(a[0], "RUN integrate-fail")
            order_ = [text(a).index(x) for x in ("TaskStop ag1", "tempo_run.py", f"agent {DIR} done ag1",
                                                 "teardown --task", "/wt/T-001-qa")]
            self.assertEqual(order_, sorted(order_))
            self.assertIn(f"log {DIR} INTEGRATE integration.md FAIL --to BUILD", a[2])

    def test_beside_reviewers_the_run_goes_on(self):
        self.s["overlap"] = {"head": TASK, "files": {}, "took": "new"}
        self.s["agents"] = {"ag1": agent("reviewer-spec", "review/spec-r1.md")}
        a = beside(self.s, self.facts(integrate_run=self.run_("running")))
        self.assertEqual(a[0], "RUN integrate-wait")
        self.assertIn("3.9.1 steps 4 and 5", text(a))
        self.assertEqual(beside(self.s, self.facts())[0], "RUN integrate")
        self.judge(f"integrate:{TASK[:7]}", "agent")
        self.assertEqual(beside(self.s, self.facts())[0], "AGENT integrator")
        self.s["agents"]["ag2"] = agent(f"integrator-{TASK[:7]}", "integration.md")
        self.assertIsNone(beside(self.s, self.facts()))


class FastLane(unittest.TestCase):
    def setUp(self):
        self.s = state("INTEGRATE", lane="S", fast=True, orders={"WO-01": stored("WO-01")})

    def ask(self, head=TASK):
        return integrate(self.s, facts(git={"WO-01": built("WO-01", in_task=True)}, task_head=head,
                                       runs=[builder("WO-01", 1)],
                                       integration={"file": "integration.md", "result": "PASS", "head": head,
                                                    "returned": [], "at": 1000.0},
                                       integrate_run={"id": "r1", "status": "ended", "position": 5, "started": 0.0}))

    def judge(self, choice, head=TASK):
        self.s["judgements"][f"lane-limits:{head[:7]}"] = {"choice": choice, "why": "size: 5 files", "at": ""}

    def test_a_passed_integrate_runs_the_limits_first(self):
        a = self.ask()
        self.assertEqual(a[0], "RUN lane-limits")
        self.assertIn(f"tempo_lane.py {DIR} --repo /repo --base {BASE} --head {TASK}", text(a))
        self.assertIn(f"judge {DIR} lane-limits:{TASK[:7]} <s|m>", a[2])

    def test_s_goes_on_to_review(self):
        self.judge("s")
        self.assertEqual(self.ask()[0], "RUN integrate-pass")

    def test_m_moves_the_task_to_lane_m(self):
        self.judge("m")
        a = self.ask()
        self.assertEqual(a[0], "RUN to-lane-m")
        self.assertIn("size: 5 files", text(a))

    def test_a_lane_jorge_set_stays(self):
        self.s["keep_lane"] = True
        self.judge("m")
        self.assertEqual(self.ask()[0], "RUN integrate-pass")

    def test_a_new_head_after_a_fix_owes_the_limits_again(self):
        self.judge("s")
        self.assertEqual(self.ask("e" * 40)[0], "RUN lane-limits")

    def test_it_integrates_in_one_call_with_no_overlap(self):
        self.s["judgements"][f"drift:{SEVEN['WO-01']}"] = {"choice": "none", "why": "", "at": ""}
        a = integrate(self.s, facts(git={"WO-01": built("WO-01")}))
        self.assertEqual(a[0], "RUN integrate")
        self.assertIn("--kind LAST", text(a))
        self.assertNotIn("--merge-only", text(a))


class Unknown(unittest.TestCase):
    def test_each_needed_fact_unknown_is_unplaced(self):
        for stage, decide in fb.STAGES.items():
            for name in fb.NEEDS[stage]:
                a = decide(state(stage, next="do the thing"), facts() | {name: None})
                self.assertEqual(a[0], "READ unplaced", (stage, name))
                self.assertIn(name, a[3])

    def test_an_absent_value_is_an_answer(self):
        for stage, decide in fb.STAGES.items():
            a = decide(state(stage), facts({}, task_head=""))
            self.assertNotEqual(a[0], "READ unplaced", stage)

    def test_an_unknown_inside_a_step_is_unplaced(self):
        s = state(orders={"WO-01": stored("WO-01")})
        a = build(s, facts(git={"WO-01": built("WO-01", keep_out=None)}))
        self.assertEqual(a[0], "READ unplaced")
        self.assertIn("keep_out", a[3])
        names = facts()["names"] | {"worktree_root": None}
        for decide, stage in ((build, "BUILD"), (integrate, "INTEGRATE")):
            self.assertIn("names.worktree_root", decide(state(stage), facts(names=names))[3])
        self.assertIn("task_head", build(state(), facts(task_head=None))[3])


BAD = "a'b \"c $(touch PWNED) ; touch PWNED\nACTION: x"


class Brief(unittest.TestCase):
    """A run from a brief gives brief.md and brief-check.txt to every architect call, and to no builder."""

    def test_every_architect_call_of_build_is_given_the_brief(self):
        brief = "/b r/brief.md"
        blocked = state(orders={"WO-01": stored("WO-01", "ISSUED")}, brief=brief)
        s = state(orders={"WO-01": stored("WO-01")}, judged=passed("WO-01"), brief=brief)
        fr = {"source": "QA", "file": "qa-r1.md", "position": 10, "orders": {"WO-01": {"small": True, "what": ["x"]}}}
        cases = [(state(brief=brief), facts({})),
                 (blocked, facts(reports={"WO-01": report("BLOCKED")}, git={"WO-01": built("WO-01")},
                                 runs=[builder("WO-01", 1)])),
                 (s, facts(git={"WO-01": built("WO-01", in_task=True)}, fix_round=fr, runs=[builder("WO-01", 1)]))]
        for st, f in cases:
            a = build(st, f)
            line = next(x for x in a[1] if "--role architect" in x)
            self.assertIn(f"--input '{brief}'", line, a[0])
            self.assertIn(f"--input {DIR}/brief-check.txt", line, a[0])
        without = state()
        self.assertNotIn("brief", text(build(without, facts({}))))
        wave = build(state(brief=brief), facts(task_head=""))
        self.assertNotIn("brief", text(wave))


def order_check(position):
    return {"label": "reviewer-order-01", "output": f"{DIR}/review/order-01.md", "position": position,
            "end": position + 1}


def architect(start, end="done"):
    return {"label": "architect", "output": f"{DIR}/spec.md", "position": start,
            "end": start + 1 if end == "done" else end}


class Scope(unittest.TestCase):
    """A scope judged `fix` or `amend` is carried out by the runs that started after the judgement."""
    CODE = f"scope:WO-01@{SEVEN['WO-01']}"

    def at(self, choice, *runs, pos=5, head=None, **more):
        s = state(orders={"WO-01": stored("WO-01")}, judged=[(self.CODE, choice), ("plan:1", "ok")])
        f = facts(git={"WO-01": built("WO-01", head=head)}, runs=[builder("WO-01", 1), *runs],
                  judged={self.CODE: pos}, **more)
        return s, f

    def said(self, s, f):
        return build(s, f)

    def test_fix_is_owed_until_a_builder_run_after_the_judgement_ends(self):
        self.assertEqual(build(*self.at("fix"))[0], "AGENT fix")
        self.assertEqual(build(*self.at("fix", builder("WO-01", 6, end=None)))[0], "AGENT fix")  # killed on the way
        a = build(*self.at("fix", builder("WO-01", 6)))
        self.assertEqual(a[0], "JUDGE scope")
        self.assertIn("judged `fix` before, and the rebuild made no commit", text(a))
        self.assertEqual(build(*self.at("pass", builder("WO-01", 6)))[0], "RUN build-done")

    def test_amend_owes_the_architect_then_the_builder_then_the_check_again(self):
        self.assertEqual(build(*self.at("amend"))[0], "AGENT amend")
        self.assertEqual(build(*self.at("amend", architect(6, end=None)))[0], "AGENT amend")  # killed on the way
        self.assertEqual(build(*self.at("amend", architect(6)))[0], "AGENT fix")
        early = builder("WO-01", 6)
        self.assertEqual(build(*self.at("amend", early, architect(8)))[0], "AGENT fix")
        self.assertEqual(build(*self.at("amend", architect(6), builder("WO-01", 8, end=None)))[0], "AGENT fix")
        a = build(*self.at("amend", architect(6), builder("WO-01", 8)))
        self.assertEqual(a[0], "JUDGE scope")
        self.assertIn("judged `amend` before", text(a))
        self.assertEqual(build(*self.at("pass", architect(6), builder("WO-01", 8)))[0], "RUN build-done")

    def test_a_new_head_owes_its_own_check(self):
        a = build(*self.at("amend", architect(6), builder("WO-01", 8), head="9" * 40))
        self.assertEqual(a[0], "JUDGE scope")
        self.assertNotIn("before", text(a))

    def test_a_judgement_with_no_position_is_unplaced(self):
        s, f = self.at("fix")
        f["judged"] = {}
        self.assertEqual(build(s, f)[0], "READ unplaced")


class Chain(unittest.TestCase):
    """`chain-rebase` moves the task branch, so it is printed only while that branch holds nothing but the chain."""

    def waves(self, log=(), pr=None, fix_round=None):
        orders = {"WO-01": order(), "WO-02": order(("WO-01", "start")), "WO-03": order(),
                  "WO-04": order(("WO-03", "start"))}
        git = {k: built(k, in_task=k != "WO-01") for k in orders}
        s = state(lane="L", orders={k: stored(k, check="no") for k in orders},
                  judged=passed(*orders), **({"pr": pr} if pr else {}))
        runs = [builder("WO-01", 1), builder("WO-03", 1), builder("WO-02", 3), builder("WO-04", 3),
                order_check(8), builder("WO-01", 20)]
        return s, facts(orders, git=git, order_checks={"WO-01": {"blocking": 1}}, runs=runs, log=list(log),
                        fix_round=fix_round or {})

    def logged(self, position, result="PASS"):
        return {"stage": "INTEGRATE", "result": result, "to": "REVIEW", "position": position,
                "artifact": "integration.md"}

    def test_a_review_fix_after_the_integrates_moves_no_branch(self):
        fr = {"source": "REVIEW", "file": "findings-r1.md", "position": 15,
              "orders": {"WO-01": {"small": True, "what": ["F-1: a thing"]}}}
        for pr in (None, "https://example.invalid/pull/1"):
            a = build(*self.waves([self.logged(10), self.logged(12)], pr=pr, fix_round=fr))
            self.assertEqual(a[0], "RUN build-done", a)
            self.assertNotIn("reset --hard", text(a) + a[2])
            self.assertNotIn("branch -f", text(a) + a[2])

    def chain(self, **over):
        git = {"WO-01": built("WO-01"), "WO-02": built("WO-02", start=HEAD["WO-01"])}
        s = state(lane="L", orders={"WO-01": stored("WO-01", check="no"), "WO-02": stored("WO-02", check="no")},
                  judged=passed("WO-01", "WO-02"), **over.pop("state", {}))
        return s, facts(over.pop("orders", CHAIN), git=over.pop("git", git), order_checks={"WO-01": {"blocking": 1}},
                        runs=[builder("WO-01", 5), builder("WO-02", 7), order_check(8), builder("WO-01", 9)], **over)

    def test_a_serial_chain_with_no_integrate_still_gets_the_step(self):
        self.assertEqual(build(*self.chain())[0], "RUN chain-rebase")

    def test_an_integrate_before_the_chain_started_does_not_stop_it(self):
        self.assertEqual(build(*self.chain(log=[self.logged(2)]))[0], "RUN chain-rebase")

    def test_each_condition_alone_stops_it(self):
        fr = {"source": "REVIEW", "file": "f.md", "position": 8, "orders": {"WO-01": {"small": True, "what": []}}}
        three = {**CHAIN, "WO-03": order()}
        cases = {"an integrate since the first build, whatever its result": {"log": [self.logged(6, "FAIL")]},
                 "a fix round": {"fix_round": fr},
                 "a pr": {"state": {"pr": "https://example.invalid/pull/1"}},
                 "more prs": {"state": {"prs": [{"url": "https://example.invalid/pull/2"}]}},
                 "a wave that is not alone": {"orders": three}}
        for name, over in cases.items():
            with self.subTest(name):
                self.assertNotEqual(build(*self.chain(**over))[0], "RUN chain-rebase")


class Removed(unittest.TestCase):
    """A fix whose worktree is gone: a branch with commits the task branch lacks is never moved."""

    def fix(self, in_task):
        s = state(orders={"WO-01": stored("WO-01")}, judged=passed("WO-01"))
        fr = {"source": "INTEGRATE", "file": "integration.md", "position": 10,
              "orders": {"WO-01": {"small": True, "what": ["a test"]}}}
        f = facts(git={"WO-01": built("WO-01", in_task=in_task)}, fix_round=fr, runs=[builder("WO-01", 1)],
                  holds=[11])
        return build(s, f)

    def test_unmerged_commits_keep_their_branch(self):
        a = self.fix(False)
        self.assertIn("git -C /repo worktree add /wt/T-001-wo-01 tempo/x-wo-01", text(a))
        self.assertNotIn("-B", text(a))

    def test_a_branch_left_behind_by_a_passed_integrate_is_reset_too(self):
        s = state(orders={"WO-01": stored("WO-01")}, judged=passed("WO-01"))
        fr = {"source": "REVIEW", "file": "findings-r1.md", "position": 10,
              "orders": {"WO-01": {"small": True, "what": ["F-1"]}}}
        f = facts(git={"WO-01": built("WO-01", in_task=False)}, fix_round=fr, runs=[builder("WO-01", 1)],
                  log=[{"stage": "INTEGRATE", "result": "PASS", "to": "REVIEW", "position": 5,
                        "artifact": "integration.md"}])
        self.assertIn("git -C /wt/T-001-wo-01 reset --hard feat/x", text(build(s, f)))

    def test_a_merged_branch_is_made_again_from_the_task_branch(self):
        self.assertIn("worktree add /wt/T-001-wo-01 -B tempo/x-wo-01 feat/x", text(self.fix(True)))


class PlanChecks(unittest.TestCase):
    """The plan checks run after each architect call, in BUILD too."""

    def at(self, lane="S", judged=(), runs=(), **more):
        s = state(lane=lane, orders={"WO-01": stored("WO-01", "ISSUED")}, judged=list(judged), **more)
        orders = {"WO-01": order(files=[f"src/{n}.py" for n in range(5)])}
        return s, facts(orders, reports={"WO-01": report("BLOCKED")}, git={"WO-01": built("WO-01")},
                        runs=[builder("WO-01", 1), *runs])

    def test_an_amend_is_checked_before_the_builder_starts(self):
        a = build(*self.at(runs=[architect(4)]))
        self.assertEqual(a[0], "JUDGE plan")
        for words in ("tempo_spec_slice.py", "--check", "tempo_cost.py", "src/4.py", "--lane M", "lane.md",
                      "after-stage.md 2.4", "plan:1", "'<ok|raise|keep|return>'"):
            self.assertIn(words, text(a) + a[2])
        s, f = self.at(runs=[architect(4)])
        self.assertEqual(beside(s, f)[0], "JUDGE plan")

    def test_return_amends_and_the_new_call_is_judged(self):
        a = build(*self.at(judged=[("plan:1", "return")], runs=[architect(4)]))
        self.assertEqual(a[0], "AGENT amend")
        self.assertIn("failed checks", text(a))
        a = build(*self.at(judged=[("plan:1", "return")], runs=[architect(4), architect(6)]))
        self.assertEqual(a[0], "JUDGE plan")
        self.assertIn("plan:2", a[2])

    def test_no_raise_past_lane_s_or_for_a_child(self):
        for lane, parent in (("M", None), ("L", None), ("S", "/ws/.tempo/T-9")):
            a = build(*self.at(lane, runs=[architect(4)], parent=parent))
            self.assertIn("'<ok|keep|return>'", a[2])
            self.assertNotIn("--lane", text(a))

    def test_nothing_is_owed_after_handoff_or_with_no_architect_or_with_one_in_flight(self):
        self.assertNotEqual(build(*self.at(judged=[("plan:1", "ok")], runs=[architect(4)]))[0], "JUDGE plan")
        self.assertNotEqual(build(*self.at())[0], "JUDGE plan")
        self.assertNotEqual(build(*self.at(runs=[architect(4)], agents={"a": agent("architect", "spec.md")}))[0],
                            "JUDGE plan")

    def test_an_amend_names_the_rule_for_a_missing_source(self):
        a = build(*self.at())
        self.assertEqual(a[0], "AGENT amend")
        self.assertIn("after-stage.md, 2.4", text(a))


class OpenPlan(unittest.TestCase):
    """While the newest ended architect run is not judged, or judged `return`, no step starts or continues a builder."""

    def cases(self, verdict):
        """{name: (the builder's answer once the plan is SETTLED, state, facts)}; architect runs end at 13 and, with
        `verdict` given, the plan of the first is judged so."""
        def made(orders=None, judged=(), plan=verdict, **more):
            return state(orders=orders or {"WO-01": stored("WO-01")},
                         judged=[*judged, *([("plan:1", plan)] if plan else [])], **more)

        def told(runs=(), **over):
            over.setdefault("git", {"WO-01": built("WO-01")})
            return facts(runs=[*runs, architect(12)], **over)

        one = [builder("WO-01", 1)]
        done = passed("WO-01")
        scoped = f"scope:WO-01@{SEVEN['WO-01']}"
        out = {"a blocked order": ("AGENT wave", made({"WO-01": stored("WO-01", "ISSUED")}),
                                   told(one, reports={"WO-01": report("BLOCKED")})),
               "a scope judged amend": ("AGENT fix", made(judged=[(scoped, "amend")]),
                                        told(one, judged={scoped: 2})),
               "a scope judged fix": ("AGENT fix", made(judged=[(scoped, "fix")]), told(one, judged={scoped: 5})),
               "an order check with a HIGH": ("AGENT order-fix",
                                              made({"WO-01": stored("WO-01", check="owed")}, judged=done),
                                              told([*one, order_check(6)], order_checks={"WO-01": {"blocking": 1}})),
               "a free place for a preflight": (
                   "AGENT preflight", made({"WO-01": stored("WO-01", "ISSUED")},
                                           agents={"b": agent("builder-01", "report-01.md")}),
                   facts(CHAIN, task_head="", runs=[architect(12)])),
               "a report with a CUT line": ("JUDGE deviation", made(judged=done),
                                            told(one, reports={"WO-01": report("PASS", ("CUT", "a step"))}))}
        for source, small in (("QA", True), ("REVIEW", False)):
            fr = {"source": source, "file": "findings-r1.md", "position": 10,
                  "orders": {"WO-01": {"small": small, "what": ["F-1: a thing"]}}}
            out[f"a {source} fix round"] = ("AGENT fix", made(judged=done),
                                            told(one, git={"WO-01": built("WO-01", in_task=True)}, fix_round=fr))
        chain = {"WO-01": stored("WO-01", check="no"), "WO-02": stored("WO-02", check="no")}
        out["a late finding of a serial chain"] = (
            "RUN chain-rebase", made(chain, judged=passed("WO-01", "WO-02"), lane="L"),
            facts(CHAIN, git={"WO-01": built("WO-01"), "WO-02": built("WO-02", start=HEAD["WO-01"])},
                  order_checks={"WO-01": {"blocking": 1}},
                  runs=[builder("WO-01", 5), builder("WO-02", 7), order_check(8), builder("WO-01", 9), architect(12)]))
        return out

    def flying(self, s, f):
        """A second architect run, still going."""
        s = {**s, "agents": {**s["agents"], "a": agent("architect", "spec.md")}}
        return s, {**f, "runs": [*f["runs"], architect(16, end=None)]}

    def starts_a_builder(self, answer):
        if not answer:
            return False
        said = text(answer) + "\n" + answer[2]
        return "--role builder" in said or bool(re.search(r"agent \S+ start [^\n]*(builder|preflight)-", said)) \
            or answer[0] in ("RUN chain-rebase", "JUDGE deviation")

    def test_no_builder_step_while_the_plan_is_open(self):
        for verdict in ("return", None):
            for name, (_, s, f) in self.cases(verdict).items():
                s, f = self.flying(s, f)
                for step in (*fb.BUILD_STEPS, *fb.BUILD_BESIDE):
                    with self.subTest(f"{verdict}: {name}"):
                        a = fb._first(fb.Task(s, f), (step,))
                        self.assertFalse(self.starts_a_builder(a), a)
                self.assertFalse(self.starts_a_builder(beside(s, f)), name)

    def test_with_no_architect_in_flight_the_plan_comes_first(self):
        for verdict, action in ((None, "JUDGE plan"), ("return", "AGENT amend")):
            for name, (_, s, f) in self.cases(verdict).items():
                with self.subTest(f"{verdict}: {name}"):
                    if name in ("a QA fix round", "a REVIEW fix round"):
                        f = {**f, "runs": [*f["runs"]]}
                    self.assertEqual(build(s, f)[0], action)

    def test_a_settled_plan_starts_the_builder_beside_an_architect_too(self):
        for name, (action, s, f) in self.cases("ok").items():
            with self.subTest(name):
                # chain-rebase is no step beside an agent: it is asked with none in flight
                a = build(s, f) if action == "RUN chain-rebase" else beside(*self.flying(s, f))
                self.assertEqual(a and a[0], action)
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")}, judged=[("plan:1", "ok")])
        a = beside(*self.flying(s, facts(TWO, task_head="", reports={"WO-01": report("BLOCKED")},
                                         git={"WO-01": built("WO-01")}, runs=[builder("WO-01", 1), architect(12)])))
        self.assertIn("builder-02", text(a))

    def test_the_other_steps_go_on_while_the_plan_is_open(self):
        def at(stored_, judged=(), lane="M", reports=None, **over):
            s = state(lane=lane, orders=stored_, judged=[*judged, ("plan:1", "return")])
            over.setdefault("git", {"WO-01": built("WO-01")})
            f = facts(reports=reports or {}, runs=[builder("WO-01", 1), architect(12)], **over)
            return beside(*self.flying(s, f))

        self.assertEqual(at({"WO-01": stored("WO-01")})[0], "JUDGE scope")
        self.assertEqual(at({"WO-01": stored("WO-01", "ISSUED")}, reports={"WO-01": report()})[0], "RUN wo-done")
        a = at({"WO-01": stored("WO-01", check="owed")}, passed("WO-01"), "L", orders=CHAIN)
        self.assertEqual(a[0], "AGENT order-check")

    def test_the_integrate_is_not_held_by_the_plan(self):
        """INTEGRATE has no plan check, so a step held there would never be given."""
        s = state(stage="INTEGRATE", judged=[("plan:1", "return")])
        t = fb.Task(s, facts(runs=[architect(12)]))
        answer = ("RUN chain-rebase", [], "", "")
        self.assertEqual(fb._first(t, (lambda _: answer,)), answer)

    def test_from_a_block_to_the_next_wave(self):
        s = state(orders={"WO-01": stored("WO-01", "ISSUED")})
        f = facts(reports={"WO-01": report("BLOCKED")}, git={"WO-01": built("WO-01")}, runs=[builder("WO-01", 1)])
        self.assertEqual(build(s, f)[0], "AGENT amend")
        f["runs"].append(architect(4))
        self.assertEqual(build(s, f)[0], "JUDGE plan")
        s["judgements"]["plan:1"] = {"choice": "return", "why": "a slice failed", "at": ""}
        self.assertEqual(build(s, f)[0], "AGENT amend")
        flying, later = self.flying(s, f)
        self.assertIsNone(beside(flying, later))
        f["runs"].append(architect(8))
        self.assertEqual(build(s, f)[0], "JUDGE plan")
        s["judgements"]["plan:2"] = {"choice": "ok", "why": "w", "at": ""}
        self.assertEqual(build(s, f)[0], "AGENT wave")


class Cleared(unittest.TestCase):
    """Only a CLEARED order gets its order check or the chain: no builder of it in flight, its scope judged `pass` at
    its head, and each deviation that is asked about judged at that head."""

    THREE = ("RUN chain-forward", "RUN order-check-owed", "AGENT order-check")
    CUT = ("CUT", "a step")

    def at(self, lane="M", check=None, said=(), plan="return", flying=True, head=None, runs=(), **over):
        """WO-01 DONE with a CUT line in its report, WO-02 to start after it."""
        more = {"check": check} if check else {}
        agents = {"a": agent("architect", "spec.md")} if flying else {}
        s = state(lane=lane, agents=agents, judged=[*said, *([("plan:1", plan)] if plan else [])],
                  orders={"WO-01": stored("WO-01", **more), "WO-02": stored("WO-02", "ISSUED")})
        over.setdefault("git", {"WO-01": built("WO-01", head=head)})
        over.setdefault("reports", {"WO-01": report("PASS", self.CUT)})
        arch = [architect(12), *([architect(16, end=None)] if flying else [])]
        return s, facts(CHAIN, runs=[builder("WO-01", 1), *runs, *arch], **over)

    def scope(self, choice, head=SEVEN["WO-01"]):
        return (f"scope:WO-01@{head}", choice)

    def deviation(self, head=SEVEN["WO-01"]):
        return (f"deviation:WO-01@{head}", "amended")

    def test_an_order_not_cleared_gets_none_of_the_three(self):
        short = {"a deviation not judged": [self.scope("pass")],
                 "a scope judged fix": [self.scope("fix"), self.deviation()],
                 "a scope judged amend": [self.scope("amend"), self.deviation()]}
        for plan in ("return", None):
            for name, judged in short.items():
                for lane, check in (("M", None), ("L", None), ("L", "owed")):
                    with self.subTest(f"{name}, plan {plan}, lane {lane}, check {check}"):
                        over = {"judged": {code: 5 for code, _ in judged}}
                        self.assertIsNone(beside(*self.at(lane, check, judged, plan, **over)))

    def test_an_amendment_still_being_written_holds_the_order_under_a_settled_plan(self):
        code = self.scope("amend")[0]
        for lane, check in (("M", None), ("L", None), ("L", "owed")):
            with self.subTest(f"lane {lane}, check {check}"):
                a = beside(*self.at(lane, check, [self.scope("amend"), self.deviation()], "ok", judged={code: 14}))
                self.assertNotIn(a and a[0], self.THREE)

    def test_a_cleared_order_gets_each_of_the_three_while_the_plan_is_open(self):
        judged = [self.scope("pass"), self.deviation()]
        for lane, check, action in (("M", None, "RUN chain-forward"), ("L", None, "RUN order-check-owed"),
                                    ("L", "owed", "AGENT order-check")):
            with self.subTest(action):
                a = beside(*self.at(lane, check, judged))
                self.assertEqual(a and a[0], action)

    def test_a_cleared_order_is_not_held_by_one_that_is_not(self):
        s = state(orders={k: stored(k, check="owed") for k in TWO},
                  judged=[*passed("WO-01", "WO-02"), ("plan:1", "return")], agents={"a": agent("architect", "spec.md")})
        f = facts(TWO, git={k: built(k) for k in TWO}, reports={"WO-01": report("PASS", self.CUT)},
                  runs=[architect(12), architect(16, end=None)])
        a = beside(s, f)
        self.assertEqual(a[0], "AGENT order-check")
        self.assertNotIn("reviewer-order-01", text(a))
        self.assertIn("reviewer-order-02", text(a))

    def test_the_whole_way_from_a_cut_to_the_chain(self):
        def now(check=None, said=(), head=None, **over):
            return build(*self.at("L", check, said, "ok", False, head, **over))

        self.assertEqual(now(said=[self.scope("pass")])[0], "JUDGE deviation")
        new, seven = "9" * 40, "9" * 7
        judged = [self.scope("pass"), self.deviation()]
        self.assertEqual(now(said=judged, head=new)[0], "JUDGE scope")
        judged.append(self.scope("pass", seven))
        self.assertEqual(now(said=judged, head=new)[0], "JUDGE deviation")
        judged.append(self.deviation(seven))
        self.assertEqual(now(said=judged, head=new)[0], "RUN order-check-owed")
        self.assertEqual(now("owed", judged, new)[0], "AGENT order-check")
        a = now("owed", judged, new, runs=[order_check(8)], order_checks={"WO-01": {"blocking": 0}})
        self.assertEqual(a[0], "RUN chain-forward")


class Wave(unittest.TestCase):
    def start(self, blocking, files=("spec.md", "review/spec-precheck.md", "prompts/common.json")):
        return build(state(), facts(task_head="", files=frozenset(files), precheck={"blocking": blocking}))

    def test_the_low_notes_of_the_precheck_reach_each_builder(self):
        a = self.start(0)
        self.assertIn(f"--input {DIR}/review/spec-precheck.md", text(a))

    def test_an_amended_precheck_is_not_passed(self):
        self.assertNotIn("spec-precheck.md", text(self.start(2)))
        self.assertNotIn("spec-precheck.md", text(self.start(0, ("spec.md", "prompts/common.json"))))

    def test_the_wave_names_its_rules(self):
        self.assertIn(f"{SKILL}/references/build.md, 3.8 steps 2, 3 and 4.1", self.start(0)[1][-1])


class Hostile(unittest.TestCase):
    def answers(self):
        repro = {"commit": BAD, "file": BAD, "name": BAD, "source": BAD, "blob": BAD}
        names = {"repo": "/re po/$(touch PWNED)", "base_branch": BAD, "task_branch": BAD,
                 "worktree_root": "/w t/$(touch PWNED)", "cfg": "cfg"}
        more = {"flow": "BUG", "task_branch": BAD, "base_commit": BAD, "base_branch": BAD, "next": BAD,
                "agents": {}, "brief": BAD}
        over = {"names": names, "repro": repro, "dir": "/re po/$(touch PWNED)/.tempo/T-001"}
        wo = {"status": "DONE", "branch": BAD, "worktree": f"/w/{BAD}"}
        g = built("WO-01", outside=[BAD], keep_out=[BAD], local_ids=[BAD])
        fr = {"source": "REVIEW", "file": BAD, "position": 10, "orders": {"WO-01": {"small": True, "what": [BAD]}}}
        done = state(orders={"WO-01": wo}, judged=passed("WO-01"), **more)
        yield build(state(**more), facts(task_head="", **over))
        yield build(state(orders={"WO-01": wo}, **more), facts(git={"WO-01": g}, **over))
        yield build(done, facts(git={"WO-01": g}, reports={"WO-01": report("PASS", ("CUT", BAD))}, **over))
        yield build(done, facts(git={"WO-01": g}, fix_round=fr, **over))
        yield build(done, facts(CHAIN, git={"WO-01": g}, **over))
        yield build(done | {"lane": "L"}, facts(CHAIN, git={"WO-01": g}, **over))
        ran = {"integrate_run": {"id": BAD, "status": "running", "position": 9}}
        for s, f in ((state("INTEGRATE", orders={"WO-01": wo}, **more), over),
                     (state("INTEGRATE", orders={"WO-01": wo}, **more), over | ran),
                     (state("INTEGRATE", orders={"WO-01": wo}, judged=[(f"drift:{SEVEN['WO-01']}", "rebased")],
                            **more), over),
                     (state("INTEGRATE", orders={"WO-01": wo}, judged=[(f"drift:{SEVEN['WO-01']}", "none")],
                            **more), over)):
            yield integrate(s, facts(git={"WO-01": built("WO-01")}, task_head="", **f))

    def test_no_command_runs_the_stored_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("python3", "git", "cfg"):
                stub = Path(tmp) / name
                stub.write_text("#!/bin/sh\n")
                stub.chmod(0o755)
            env = {**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}
            ran = 0
            for a in self.answers():
                for command in re.findall(r"`([^`]*)`", "\n".join([*a[1], a[2]])):
                    command = re.sub(r"<[\w .|/-]+>", "X", command)
                    subprocess.run(["sh", "-c", command], cwd=tmp, env=env, capture_output=True)
                    ran += 1
                self.assertFalse((Path(tmp) / "PWNED").exists(), a)
            self.assertGreater(ran, 20)


class Python39(unittest.TestCase):
    def test_no_f_string_holds_the_quote_that_encloses_it(self):
        """Python 3.9 to 3.11 cannot read it; TEMPO runs on 3.9 and later."""
        if not hasattr(tokenize, "FSTRING_START"):  # before 3.12 the imports above already failed on such a line
            return
        for name in ("tempo_flow_build.py", "tempo_facts.py", "tempo_integrate.py"):
            open_ = []
            with open(PLUGIN / "skills" / "orchestrator" / "scripts" / name, "rb") as f:
                for t in tokenize.tokenize(f.readline):
                    if t.type == tokenize.FSTRING_END:
                        open_.pop()
                    elif t.type in (tokenize.STRING, tokenize.FSTRING_START):
                        quote = t.string.lstrip("rRbBuUfF")[:1]
                        self.assertNotIn(quote, open_, f"{name}:{t.start[0]}")
                        if t.type == tokenize.FSTRING_START:
                            open_.append(quote)


class Ledger(unittest.TestCase):
    def test_each_row_has_a_place_that_is_there(self):
        for number, rule in fb.RULES.items():
            self.assertIsInstance(rule, tempo_say.Rule)
            self.assertIn(rule.kind, ("CHECK", "REFUSE", "PRINT", "AGENT", "DROP"), number)
            place, _, name = rule.where.partition(".")
            if place == "tempo_flow_build":
                self.assertTrue(callable(getattr(fb, name)), number)
            elif rule.kind == "AGENT":
                self.assertIn(rule.where, ("references/build.md", "references/integrate.md"), number)
            elif rule.kind == "REFUSE":
                self.assertEqual(place, "tempo_state", number)

    def test_every_step_of_build_and_integrate_has_a_row(self):
        for number in (*(f"3.8.{n}" for n in range(1, 10)), *(f"3.9.1.{n}" for n in range(1, 8))):
            self.assertTrue(number in fb.RULES or any(k.startswith(number + " ") for k in fb.RULES), number)


if __name__ == "__main__":
    unittest.main()
