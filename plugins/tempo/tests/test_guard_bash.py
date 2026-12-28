"""hooks/guard_bash.py, the one hook for Bash, and what tempo_state.py says of a guard Claude Code cancelled.

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_bash.py
"""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import test_guard_spawn_store as store
from test_guard_spawn_store import DETACH, PLUGIN, SCRIPTS, Base

PUSH_AND_DETACH = "git push origin develop; " + DETACH


class Bash(Base):
    def bash(self, command, env=None, script=None):
        return self.run_hook("guard_bash.py", {"tool_name": "Bash", "tool_input": {"command": command},
                                               "cwd": str(self.repo), "hook_event_name": "PreToolUse"}, env, script)

    def reason(self, out):
        self.denies(out)  # json.loads takes one object only
        return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]


class OneAnswer(Bash):
    def test_each_shape_of_decision_is_one_object_or_nothing(self):
        self.task()
        self.assertEqual(self.bash("ls"), "")
        self.assertIn("this session runs a TEMPO task", self.reason(self.bash(DETACH)))
        self.assertIn("the base branch", self.reason(self.bash("git push origin develop")))
        both = self.reason(self.bash(PUSH_AND_DETACH))
        self.assertLess(both.index("the base branch"), both.index("this session runs a TEMPO task"))

    def test_a_message_both_checks_give_is_said_once(self):
        self.task()
        env = {**self.env, "TEMPO_CHECKOUT_STORE": "0"}
        del env["TEMPO_CACHE"]  # a plugin checkout may not open the machine's store
        out = self.bash(PUSH_AND_DETACH, env)
        self.off(out, "TEMPO_CHECKOUT_STORE")
        self.assertEqual(out.count("guard is off"), 1, out)

    def test_hooks_json_runs_one_python_for_a_command(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        [bash] = [h for m in hooks if m["matcher"] == "Bash" for h in m["hooks"]]
        self.assertIn("guard_bash.py", bash["command"])
        self.assertEqual({h["timeout"] for m in hooks for h in m["hooks"]}, {15})

    def test_a_check_that_crashes_is_named_and_the_other_one_still_decides(self):
        self.task()
        copy = self.tmp / "plugin"
        for part in ("hooks", "skills/orchestrator/scripts"):
            shutil.copytree(PLUGIN / part, copy / part, ignore=shutil.ignore_patterns("__pycache__", "panel"))
        push = copy / "hooks" / "guard_push.py"
        push.write_text(push.read_text(encoding="utf-8").replace(
            "def segments(command):\n", "def segments(command):\n    raise RuntimeError('boom')\n", 1), encoding="utf-8")
        out = self.bash(PUSH_AND_DETACH, None, copy / "hooks" / "guard_bash.py")
        self.denies(out)
        self.assertIn("the push guard is off for this command, because it crashed: RuntimeError: boom",
                      json.loads(out)["systemMessage"])

    def test_input_that_cannot_be_parsed_is_silent(self):
        r = subprocess.run([sys.executable, str(PLUGIN / "hooks" / "guard_bash.py")], input="push {", env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


@unittest.skipIf(os.name == "nt", "needs a shell script as the other Python")
class RunAgain(Base):
    """On a Python that may not open the store: `sqlite3` is taken from it."""

    def test_one_run_again_does_both_checks(self):
        self.task()
        store.FixedPython.setUp_blocked(self)
        store.FixedPython.record(self)
        out = self.run_hook("guard_bash.py", {"tool_input": {"command": PUSH_AND_DETACH}, "cwd": str(self.repo)},
                            self.without)
        self.denies(out)
        for part in ("the base branch", "this session runs a TEMPO task"):
            self.assertIn(part, json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"])


class Cancelled(Base):
    def entry(self, call, script="guard_push.py", timed_out=True):
        return json.dumps({"type": "attachment", "attachment": {
            "type": "hook_cancelled", "hookName": "PreToolUse:Bash", "toolUseID": call, "hookEvent": "PreToolUse",
            "command": f'python3 "${{CLAUDE_PLUGIN_ROOT}}/hooks/{script}"', "durationMs": 7664,
            "timedOut": timed_out, "timeoutMs": 5000}}) + "\n"

    def state(self, *args):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), *args], cwd=str(self.repo), env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("GUARDS OFF", r.stdout)
        return [line for line in r.stderr.splitlines() if line.startswith("GUARDS OFF:")]

    def test_a_state_command_says_it_once_and_counts_calls(self):
        config = self.tmp / "claude"
        project = config / "projects" / "-repo"
        (project / "sid" / "subagents" / "workflows").mkdir(parents=True)
        (project / "sid.jsonl").write_text(
            self.entry("t1") + self.entry("t1", "guard_spawn.py") + self.entry("t2", timed_out=False)
            + self.entry("t3", "other.py") + '{"attachment": "hook_cancelled"}\n"hook_cancelled" {\n', encoding="utf-8")
        (project / "sid" / "subagents" / "workflows" / "a.jsonl").write_text(self.entry("t4", "guard_write.py"),
                                                                              encoding="utf-8")
        self.env.update(CLAUDE_CONFIG_DIR=str(config), CLAUDE_CODE_SESSION_ID="sid")
        d = self.task()
        [line] = self.state("set", str(d), "--stage", "BUILD")
        self.assertIn("GUARDS OFF: 2 commands or edits", line)
        self.assertEqual(self.state("set", str(d), "--stage", "BUILD"), [])


if __name__ == "__main__":
    unittest.main()
