"""Tests for tempo_flow_gates.py, which raises, judges and accepts every stop: made-up states and facts, and the files
of a stop in a temporary folder.

Run: python3 plugins/tempo/tests/run_tests.py test_flow_gates
"""
import re
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SOURCES = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SOURCES))
import tempo_asks  # noqa: E402
import tempo_facts  # noqa: E402
import tempo_flow  # noqa: E402
import tempo_flow_gates as gates  # noqa: E402
import tempo_flow_review  # noqa: E402
import test_flow_review as reviewing  # noqa: E402

SKILL = "/plug/skills/orchestrator"
SCRIPTS = f"{SKILL}/scripts"
DIR = "/repo/.tempo/T-001"
AGENTS = {"agent-1": {"label": "scout-x", "output": "explore/x.md", "prompt": "prompts/scout-x.md"}}
# the kinds of the table of orchestrator 4.1, without the one that is never an escalation of a task (GATE-CRITERIA)
KINDS = ("GATE-CLARIFY", "GATE-SPEC", "GATE-EXPLAIN", "GATE-PLAN", "GATE-PR", "NO-REPRO", "BEHAVIOUR-CHANGE",
         "OUT-OF-ORDER-DECISION", "LOOP-LIMIT", "FIX-CHAIN", "HARD-TO-UNDO", "CI-STUCK", "CHILD-STOPPED", "REPRO-TEST",
         "AUDIT", "COSTLY", "MISSING-SOURCE", "ASK")
STAGES = ("TRIAGE", "EXPLORE", "INVESTIGATE", "REPRODUCE", "ROOT-CAUSE", "SPEC", "HANDOFF", "PLAN", "PLANNED",
          "SLICES", "BUILD", "INTEGRATE", "REPOS", "JOINT-QA", "REVIEW", "QA", "SHIP", "CI-WAIT")


def task(stage="BUILD", status="RUNNING", **more):
    return {"task": "T-001", "flow": "FEATURE", "mode": "FULL", "stage": stage, "status": status, "lane": "L",
            "next": None, "waiting": None, **more}


def facts(**more):
    return {"dir": DIR, "label": "T-001", "claimed": False, "scripts": SCRIPTS, "skill": SKILL, "held": {},
            "ready": [], **more}


def answer(state, **more):
    return tempo_flow.next_action(state, facts(**more))


def stop(kind="ASK", critical=None, judged=True, file="esc-1.md"):
    return {"file": file, "kind": kind, "critical": critical, "judged": judged}


def text(a):
    return "\n".join(a["do"])


def doc(critical=None, judged=True, open_=()):
    return {"critical": critical, "judged": judged, "open": list(open_)}


def run(position=2, label="architect"):
    return {"label": label, "output": f"{DIR}/spec.md", "position": position, "end": position + 1}


def decision(question, kind="GATE-SPEC", source="spec.md"):
    return {"kind": kind, "question": question, "from": source}


def questions(do):
    """The --question of each decide command of the lines."""
    out = []
    for line in do:
        words = shlex.split(line) if line.startswith("python3 ") else []
        if "decide" in words:
            out.append(words[words.index("--question") + 1])
    return out


class OpenStop(unittest.TestCase):
    def test_it_is_asked_at_every_stage_before_agents_and_the_stage_rule(self):
        for stage in STAGES:
            for flow in ("FEATURE", "WORKSPACE"):
                with self.subTest(stage=stage, flow=flow):
                    a = answer(task(stage, flow=flow, agents=AGENTS), open_stop=stop())
                    self.assertEqual(a["action"], "ASK stop")
                    self.assertEqual(a["do"][0], f"python3 {SCRIPTS}/tempo_state.py wait {DIR} esc-1.md")
                    self.assertIn("TEMPO WAITING:", a["do"][1])
                    self.assertIn(f"{SKILL}/SKILL.md", a["do"][1])
                    self.assertIn("agent scout-x", text(a))
                    self.assertIn("record the answer in esc-1.md §6 Answer", a["then"])
                    self.assertIn(f"tempo_state.py wait {DIR} --clear", a["then"])

    def test_after_the_wait_the_answer_is_asked_waiting_also_with_a_second_file(self):
        state = task(status="WAITING-ON-JORGE", waiting="esc-1.md")
        for more in ({}, {"open_stop": stop(file="esc-2.md")}):
            self.assertEqual(answer(state, **more)["action"], "ASK waiting")
        self.assertEqual(answer({**state, "agents": AGENTS}, open_stop={})["action"], "ASK waiting")

    def test_a_key_that_is_not_there_says_none_and_a_failed_read_stops(self):
        self.assertEqual(answer(task("JOINT-QA"))["action"], "READ section")
        self.assertEqual(answer(task("JOINT-QA"), open_stop={})["action"], "READ section")
        a = answer(task("JOINT-QA", agents=AGENTS), open_stop=None)
        self.assertEqual(a["action"], "READ unplaced")
        self.assertIn("open_stop", a["why"])

    def test_a_report_only_flow_is_also_given_its_sections(self):
        a = answer(task("QA", flow="QA", autopilot=True), open_stop=stop(), held={"12": "standalone-qa.md"})
        self.assertEqual(a["action"], "ASK stop")
        self.assertIn("standalone-qa.md", text(a))

    def test_the_file_is_the_newest_that_no_event_names_and_that_holds_no_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            found = lambda *events: tempo_facts._open_stop(d, {}, list(events))  # noqa: E731
            self.assertEqual(found(), {})
            write(d, "esc-1.md", "ASK")
            write(d, "esc-2.md", "ASK")
            write(d, "esc-10.md", "COSTLY")
            self.assertEqual((found()["file"], found()["kind"]), ("esc-10.md", "COSTLY"))
            for event in ({"ev": "wait", "file": "esc-10.md"}, {"ev": "wait", "file": f"{DIR}/esc-10.md"},
                          {"ev": "decide", "kind": "COSTLY", "source": "esc-10.md §6"}):
                self.assertEqual(found(event), {}, event)
            self.assertEqual(found({"ev": "wait", "clear": True})["file"], "esc-10.md")
            for said, open_ in (("", True), ("NIL", True), ("{{NIL until Jorge answers}}", True),
                                ("Autopilot: accepted (a), 2026-01-01", True), ("yes, 2026-01-01", False)):
                write(d, "esc-10.md", "COSTLY", said=said)
                self.assertEqual(bool(found()), open_, said)

    def test_a_file_with_no_readable_kind_is_an_open_stop_of_jorge(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for content in (b"# Escalation\n", b"\xff\xfe not text"):
                (d / "esc-1.md").write_bytes(content)
                got = tempo_facts._open_stop(d, {}, [])
                self.assertEqual((got["kind"], got["judged"]), (None, False), content)
                self.assertEqual(answer(task(autopilot=True), open_stop=got)["action"], "ASK stop")


def write(d, name, kind, critical="NO", said="NIL", recommended="a"):
    """`recommended` None: §5 is NIL, nothing is recommended."""
    pick = f"{recommended}, because it is shorter. Reply \"yes\" to accept." if recommended else "NIL"
    (Path(d) / name).write_text(f"""# Escalation: T-001 / {name}

## 1 Question
Which label?

## 2 Kind
{kind}
Critical: {critical}

## 3 Context
- the label is short

## 4 Options
- (a) keep the label: nothing changes
- (b) rename the label: one file changes

## 5 Recommendation
{pick}

## 6 Answer
{said}
""", encoding="utf-8")


class Autopilot(unittest.TestCase):
    def test_a_verdict_of_none_is_accepted_with_its_decide(self):
        a = answer(task(autopilot=True, agents=AGENTS), open_stop=stop("LOOP-LIMIT"))
        self.assertEqual(a["action"], "RUN accept-stop")
        command = next(x for x in a["do"] if " decide " in x)
        words = shlex.split(command)
        self.assertEqual(words[words.index("decide") + 1:words.index("decide") + 3], [DIR, "LOOP-LIMIT"])
        for flag in ("--question", "--choice", "--why", "--instead-of", "--if-wrong"):
            self.assertIn(flag, words)
        self.assertEqual(words[words.index("--from") + 1], "esc-1.md")
        self.assertIn("Autopilot: accepted (<letter>), <date>", text(a))
        self.assertIn("raised limit", text(a))
        self.assertNotIn("tempo_state.py wait", text(a))

    def test_a_code_is_asked_and_named(self):
        a = answer(task(autopilot=True), open_stop=stop("ASK", ["DATA", "marked Critical: DATA"]))
        self.assertEqual(a["action"], "ASK stop")
        self.assertIn("DATA: marked Critical: DATA", a["why"])

    def test_the_kinds_that_are_always_asked_and_what_cannot_be_read(self):
        cases = [(task(autopilot=True), stop("GATE-CLARIFY")), (task(autopilot=True), stop("GATE-EXPLAIN")),
                 (task(autopilot=True, explain=True), stop("GATE-SPEC")),
                 (task(autopilot=True, flow="QA"), stop()), (task(autopilot=True, flow="INV"), stop()),
                 (task(autopilot=True, mode="PLAN-ONLY"), stop("GATE-PLAN")),
                 (task(autopilot=True), stop(None, judged=False)), (task(autopilot=True), stop(judged=False))]
        for state, found in cases:
            with self.subTest(state=state, found=found):
                self.assertEqual(answer(state, open_stop=found)["action"], "ASK stop")

    def test_the_explanation_holds_no_other_kind_back(self):
        a = answer(task(autopilot=True, explain=True), open_stop=stop("ASK"))
        self.assertEqual(a["action"], "RUN accept-stop")

    def test_a_file_with_several_questions_gets_one_decide_each(self):
        a = answer(task(autopilot=True), open_stop=stop("COSTLY"))
        line = next(x for x in a["do"] if "several open questions" in x)
        for words in ("one decide for each", "--question starts with that question's tag", "§6 names the letter of each"):
            self.assertIn(words, line)

    def test_off_autopilot_nothing_is_accepted(self):
        self.assertEqual(answer(task(), open_stop=stop())["action"], "ASK stop")


class Gates(unittest.TestCase):
    def spec(self, state=None, **more):
        f = facts(**{"files": frozenset({"spec.md"}), "runs": [run()], "decided": {},
                     "gates": {"spec.md": doc(open_=["D-1", "D-2"])}, **more})
        return gates.gate(state or task("SPEC", autopilot=True), f, "gate-spec", "GATE-SPEC", "spec.md",
                          ["cost lines"], "the Spec waits")

    def test_off_autopilot_it_is_asked(self):
        action, do, then, _ = self.spec(task("SPEC"))
        self.assertEqual(action, "ASK gate-spec")
        self.assertIn(f"python3 {SCRIPTS}/tempo_state.py wait {DIR} spec.md", do)
        self.assertIn("cost lines", do)
        self.assertIn("AMEND", then)
        self.assertNotIn("write ", "\n".join(do))

    def test_one_decide_for_each_open_decision(self):
        action, do, _, _ = self.spec()
        self.assertEqual(action, "RUN accept-gate")
        self.assertEqual(questions(do), ["D-1: <the question>", "D-2: <the question>"])
        for line in (x for x in do if " decide " in x):
            self.assertEqual(shlex.split(line)[-2], "--from")
        self.assertEqual([shlex.split(x)[-1] for x in do if " decide " in x], ["spec.md D-1", "spec.md D-2"])

    def test_each_owed_decision_until_none_is_left(self):
        by = {"GATE-SPEC": {"position": 9, "by": "autopilot"}}
        first, second = (decision(f"D-{n}: which?", source=f"spec.md D-{n}") for n in (1, 2))
        action, do, _, _ = self.spec(task("SPEC", autopilot=True, decisions=[first]), decided=by)
        self.assertEqual((action, questions(do)), ("RUN accept-gate", ["D-2: <the question>"]))
        both = task("SPEC", autopilot=True, decisions=[first, second])
        self.assertIsNone(self.spec(both, decided=by))
        # a decision added after marked accepts is owed
        more = {"spec.md": doc(open_=["D-1", "D-2", "D-3"])}
        self.assertEqual(questions(self.spec(both, decided=by, gates=more)[1]), ["D-3: <the question>"])
        # an accept of another kind settles nothing
        other = [decision("D-2: x", "COSTLY"), decision("D-2: x", "COSTLY", "spec.md D-2"), first]
        self.assertEqual(questions(self.spec(task("SPEC", autopilot=True, decisions=other), decided=by)[1]),
                         ["D-2: <the question>"])

    def test_an_accept_with_no_mark_settles_the_whole_gate(self):
        by = {"GATE-SPEC": {"position": 9, "by": "autopilot"}}
        more = {"spec.md": doc(open_=["D-1", "D-2", "D-3"])}  # also a D-n added after it
        for source in ("spec.md", "spec.md §1", "esc-1.md"):
            state = task("SPEC", autopilot=True, decisions=[decision("D-1: x", source=source)])
            self.assertIsNone(self.spec(state, decided=by, gates=more), source)

    def test_with_no_open_decision_one_decide_is_for_the_document(self):
        action, do, _, _ = self.spec(gates={"spec.md": doc()})
        self.assertEqual((action, questions(do)), ("RUN accept-gate", ["approve spec.md"]))

    def test_a_partly_accepted_gate_is_asked_once_the_verdict_or_autopilot_changed(self):
        by = {"GATE-SPEC": {"position": 9, "by": "autopilot"}}
        state = task("SPEC", autopilot=True, decisions=[decision("D-1: x", source="spec.md D-1")])
        action, _, _, why = self.spec(state, decided=by, gates={"spec.md": doc(["ACCESS", "D-2 opens it"], open_=["D-1", "D-2"])})
        self.assertEqual(action, "ASK gate-spec")
        self.assertIn("ACCESS", why)
        self.assertEqual(self.spec(task("SPEC", decisions=state["decisions"]), decided=by)[0], "ASK gate-spec")

    def test_an_answer_of_jorge_settles_it_and_an_amend_does_not_raise_it_again(self):
        by = {"GATE-SPEC": {"position": 9, "by": "jorge"}}
        self.assertIsNone(self.spec(decided=by))
        self.assertIsNone(self.spec(decided=by, runs=[run(), run(20)]))
        self.assertEqual(self.spec(decided={"GATE-SPEC": {"position": 1, "by": "jorge"}})[0], "RUN accept-gate")

    def test_a_pending_explanation_or_an_unread_verdict_asks(self):
        action, do, _, _ = self.spec(task("SPEC", autopilot=True, explain=True))
        self.assertEqual(action, "ASK gate-spec")
        self.assertIn("explain.md §1 to §3", "\n".join(do))
        self.assertEqual(self.spec(gates={"spec.md": doc(judged=False)})[0], "ASK gate-spec")

    def test_what_an_accept_settles_is_in_its_from(self):
        questions_ = ("approve spec.md", "Which label (D-1)?", "D-1: as in D-2?", "D-1 & D-2",
                      "D-1 (label) and D-2 (colour)", "D-1 to D-3: approve",
                      "Approve spec.md with its recommendations (D-1 to D-3)?")
        for kind, file, other in (("GATE-SPEC", "spec.md", "plan.md"), ("GATE-PLAN", "plan.md", "spec.md")):
            by = {kind: {"position": 9, "by": "autopilot"}}
            entries = {file: doc(open_=["D-1", "D-2", "D-3"])}

            def owed(question, source):
                state = task("SPEC", autopilot=True, decisions=[decision(question, kind, source)])
                got = gates.gate(state, facts(runs=[run()], decided=by, gates=entries), "x", kind, file, [], "why")
                return [x.partition(":")[0] for x in questions(got[1])] if got else []

            for question in questions_:
                with self.subTest(kind=kind, question=question):
                    self.assertEqual(owed(question, file), [])
                    self.assertEqual(owed(question, f"{file} §1"), [])
                    self.assertEqual(owed(question, f"{file} D-1"), ["D-2", "D-3"])
            for mark in (f"{file} D-12", f"{other} D-1"):
                with self.subTest(kind=kind, mark=mark):
                    self.assertEqual(owed("D-1: x", mark), ["D-1", "D-2", "D-3"])

    def test_a_pending_explanation_is_carried_in_every_mode(self):
        files = frozenset({"plan.md", "explain.md"})
        a = self.plan(task("PLANNED", mode="PLAN-ONLY", explain=True, autopilot=True), files=files)
        self.assertEqual(a["action"], "ASK gate-plan")
        line = next(x for x in a["do"] if "explain.md §1 to §3" in x)
        self.assertIn("no dialog is opened", line)
        self.assertIn("4.4.1", line)

    def test_the_explanation_is_written_before_the_plan_is_asked(self):
        for state in (task("PLANNED", mode="PLAN-ONLY", explain=True), task("PLAN", flow="WORKSPACE", explain=True),
                      task("PLAN", flow="WORKSPACE", explain=True, mode="PLAN-ONLY", autopilot=True)):
            a = self.plan(state)
            self.assertEqual((a["action"], a["then"]), ("RUN explain", "then ask again"), state)
            for words in ("task.md, context.md and plan.md", "explain.md 3.6.1", "check_doc.py"):
                self.assertIn(words, text(a))
            answered_ = self.plan(state, decided={"GATE-PLAN": {"position": 9, "by": "jorge"}})
            self.assertEqual(answered_["action"], "READ section")

    def test_a_plan_only_workspace_is_moved_to_planned_before_its_gate(self):
        state = task("PLAN", flow="WORKSPACE", mode="PLAN-ONLY")
        for autopilot in (False, True):
            a = self.plan({**state, "autopilot": autopilot})
            self.assertEqual((a["action"], a["then"]), ("RUN plan-done", "then ask again"))
            for words in ("check_doc.py", "tempo_cost.py", "architect once", "workspaces.md 6.5"):
                self.assertIn(words, text(a))
            self.assertEqual(a["do"][-1], f"python3 {SCRIPTS}/tempo_state.py set {DIR} --stage PLANNED")
            self.assertNotIn("tempo_state.py wait", text(a))
        a = self.plan({**state, "stage": "PLANNED"})
        self.assertEqual(a["action"], "ASK gate-plan")
        self.assertIn("workspaces.md 6.5", text(a))
        self.assertEqual(self.plan({**state, "agents": AGENTS})["action"], "WAIT agents")
        self.assertEqual(self.plan({**state, "mode": "FULL"})["action"], "ASK gate-plan")
        got = self.plan(state, decided={"GATE-PLAN": {"position": 9, "by": "jorge"}})
        self.assertEqual(got["action"], "READ section")
        self.assertEqual(self.plan(state, decided=None)["action"], "READ unplaced")

    def test_a_failed_read_is_unplaced(self):
        for more, name in (({"gates": None}, "gates"), ({"decided": None}, "decided"), ({"runs": None}, "runs")):
            action, _, _, why = self.spec(**more)
            self.assertEqual(action, "READ unplaced")
            self.assertIn(name, why)

    def plan(self, state, **more):
        return answer(state, **{"files": frozenset({"plan.md"}), "runs": [run()], "decided": {},
                                "gates": {"plan.md": doc(open_=["D-1"])}, "open_stop": {}, **more})

    def test_a_plan_only_plan_is_always_asked(self):
        a = self.plan(task("PLANNED", mode="PLAN-ONLY", autopilot=True))
        self.assertEqual(a["action"], "ASK gate-plan")
        self.assertIn("check_doc.py", a["do"][0])
        self.assertIn("tempo_cost.py", a["do"][1])
        self.assertIn("plan-only.md 3.13", text(a))

    def test_the_plan_of_a_workspace_is_accepted_on_autopilot_and_asked_off_it(self):
        state = task("PLAN", flow="WORKSPACE", autopilot=True)
        a = self.plan(state)
        self.assertEqual((a["action"], questions(a["do"])), ("RUN accept-gate", ["D-1: <the question>"]))
        self.assertIn("workspaces.md 6.5", text(a))
        self.assertEqual(self.plan({**state, "autopilot": False})["action"], "ASK gate-plan")
        self.assertEqual(self.plan(state, files=frozenset())["action"], "READ section")
        self.assertEqual(self.plan(task("PLAN"))["action"], "READ section")

    def test_an_amend_after_an_answer_or_an_accept_does_not_raise_the_plan_gate(self):
        state = task("PLAN", flow="WORKSPACE", autopilot=True, decisions=[decision("D-1: x", "GATE-PLAN", "plan.md D-1")])
        for by in ("jorge", "autopilot"):
            a = self.plan(state, decided={"GATE-PLAN": {"position": 9, "by": by}}, runs=[run(), run(20)])
            self.assertEqual(a["action"], "READ section", by)

    def test_agents_in_flight_come_before_the_plan_gate(self):
        self.assertEqual(self.plan(task("PLAN", flow="WORKSPACE", agents=AGENTS))["action"], "WAIT agents")

    def test_the_facts_of_the_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "spec.md").write_text("# Spec\n\n## 1 Assumptions and open decisions\n"
                                       "- D-1: Which label? Options: (a) short (b) long. Recommended: a, because it fits. "
                                       "Critical: NO.\n"
                                       "- D-2: Who reads it? Options: (a) everyone (b) its owner. Recommended: b, because "
                                       "it is private. Critical: ACCESS.\n", encoding="utf-8")
            got = tempo_facts._gates(d, {})
            self.assertEqual(list(got), ["spec.md"])
            self.assertEqual(got["spec.md"]["open"], ["D-1", "D-2"])
            self.assertEqual((got["spec.md"]["critical"][0], got["spec.md"]["judged"]), ("ACCESS", True))


class Raise(unittest.TestCase):
    RAISED = ("GATE-CLARIFY", "NO-REPRO", "BEHAVIOUR-CHANGE", "GATE-EXPLAIN", "COSTLY", "LOOP-LIMIT",
              "OUT-OF-ORDER-DECISION", "FIX-CHAIN", "MISSING-SOURCE", "AUDIT", "GATE-PR", "ASK", "CI-STUCK")

    def raised(self, state, kind):
        file = "explain.md" if kind == "GATE-EXPLAIN" else "esc-<N>.md"
        return gates.raise_stop(state, facts(), "x", kind, ["the words"], "why", file=file)

    def test_each_kind_off_autopilot_is_written_waited_on_sent_and_recorded(self):
        for kind in self.RAISED:
            with self.subTest(kind):
                action, do, then, why = self.raised(task(), kind)
                body = "\n".join(do)
                self.assertEqual((action, do[0], why), ("ASK x", "the words", "why"))
                self.assertIn("tempo_state.py wait ", body)
                self.assertIn("TEMPO WAITING:", body)
                self.assertIn("record the answer in ", then)
                self.assertIn("--clear", then)
                if kind != "GATE-EXPLAIN":
                    for word in ("esc-<N>.md", f"kind {kind}", "Critical:", "recommended option", "gates.md 4.1"):
                        self.assertIn(word, body)

    def test_each_kind_on_autopilot_is_written_and_asked_again_unless_always_asked(self):
        for kind in self.RAISED:
            with self.subTest(kind):
                action, do, then, _ = self.raised(task(autopilot=True), kind)
                if kind in ("GATE-CLARIFY", "GATE-EXPLAIN"):
                    self.assertEqual(action, "ASK x")
                else:
                    self.assertEqual((action, then), ("RUN stop-file", "then ask again"))
                    body = "\n".join(do)
                    self.assertNotIn(" wait ", body)
                    self.assertNotIn("TEMPO WAITING:", body)
                    self.assertIn("Critical:", body)

    def reading(self, state):
        fx = reviewing.facts(findings=reviewing.found(blocking=1, reading=1))
        answer = tempo_flow_review.STAGES["REVIEW"]({**reviewing.state(), **state}, fx)
        return answer[0], "\n".join(answer[1])

    def test_a_reading_question_is_written_with_no_recommendation(self):
        for flow in ("FEATURE", "BUG"):
            action, body = self.reading({"autopilot": True, "flow": flow})
            self.assertEqual(action, "RUN stop-file")
            self.assertIn("§5 is NIL", body)
            self.assertIn("NO-RECOMMENDATION", body)
            self.assertNotIn("with a recommended option", body)
            action, body = self.reading({"flow": flow})
            self.assertEqual(action, "ASK reading")
            self.assertIn("ask for a letter", body)
            self.assertIn("§5 is NIL", body)
            self.assertNotIn("with a recommended option", body)

    def test_the_stage_modules_raise_these_kinds_and_no_step_leaves_it_to_the_text(self):
        kinds = set()
        for name in ("plan", "build", "review", "ship"):
            source = (SOURCES / f"tempo_flow_{name}.py").read_text(encoding="utf-8")
            self.assertNotRegex(source, r"escalation rules say|§4\.2 says")
            self.assertNotRegex(source, r"ASK [a-z]+-?[a-z]*\"")
            for call in re.findall(r"raise_stop\([^\n]*(?:\n[^\n]*)?", source):
                kinds.update(k for k in re.findall(r"\"([A-Z][A-Z-]+[A-Z])\"", call))
        self.assertEqual(kinds, set(self.RAISED) - {"OUT-OF-ORDER-DECISION"})  # ask_reading names that one by a variable


class NotLoosened(unittest.TestCase):
    def test_every_kind_and_code_is_accepted_only_where_the_script_lets_it_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            accepted = []
            for kind in KINDS:
                for code in (*tempo_asks.CRITICAL, "NO", "banana"):
                    write(d, "esc-1.md", kind, code)
                    got = tempo_facts._open_stop(d, {}, [])
                    a = answer(task(autopilot=True), open_stop=got)
                    takes = a["action"] == "RUN accept-stop"
                    if takes:
                        accepted.append(kind)
                        self.assertIsNone(tempo_asks.critical(d / "esc-1.md"), (kind, code))
                        self.assertEqual(code, "NO")
                    else:
                        self.assertEqual(a["action"], "ASK stop", (kind, code))
            self.assertIn("ASK", accepted)
            for kind in ("GATE-PR", "NO-REPRO", "MISSING-SOURCE", "GATE-CLARIFY", "GATE-EXPLAIN"):
                self.assertNotIn(kind, accepted)

    def test_a_reading_question_with_no_recommendation_is_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            for kind in ("OUT-OF-ORDER-DECISION", "BEHAVIOUR-CHANGE"):
                write(tmp, "esc-1.md", kind, recommended=None)
                got = tempo_facts._open_stop(Path(tmp), {}, [])
                self.assertEqual(answer(task(autopilot=True), open_stop=got)["action"], "ASK stop", kind)

    def test_an_answer_the_worker_refused_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "esc-1.md", "ASK")
            got = tempo_facts._open_stop(Path(tmp), {"refused": "it named no option"}, [])
            self.assertEqual(answer(task(autopilot=True), open_stop=got)["action"], "ASK stop")

    def test_the_accept_says_to_correct_the_mark_and_that_a_stand_in_is_a_missing_source(self):
        for a in (answer(task(autopilot=True), open_stop=stop()),
                  answer(task("PLAN", flow="WORKSPACE", autopilot=True), files=frozenset({"plan.md"}), runs=[],
                         decided={}, gates={"plan.md": doc()})):
            self.assertIn("correct the Critical: line", text(a))
            self.assertIn("4.5.1 step 3", text(a))
            self.assertIn("MISSING-SOURCE", text(a))
            self.assertIn("4.5.1.1", text(a))


if __name__ == "__main__":
    unittest.main()
