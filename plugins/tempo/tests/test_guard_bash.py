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
        both = self.reason(self.bash(PUSH_AND_DETACH))  # the push deny is final: the spawn check does not run
        self.assertIn("the base branch", both)
        self.assertNotIn("this session runs a TEMPO task", both)

    def copy_with(self, script, header, line):
        """A copy of the plugin whose `script` runs `line` first in the function `header` opens."""
        copy = self.tmp / "plugin"
        for part in ("hooks", "skills/orchestrator/scripts"):
            shutil.copytree(PLUGIN / part, copy / part, ignore=shutil.ignore_patterns("__pycache__", "panel"))
        changed = copy / "hooks" / script
        text = changed.read_text(encoding="utf-8")
        self.assertIn(header, text)
        changed.write_text(text.replace(header, f"{header}    {line}\n", 1), encoding="utf-8")
        return copy / "hooks" / "guard_bash.py"

    def test_a_slow_spawn_check_does_not_cost_the_push_deny(self):
        self.task()
        slow = self.copy_with("guard_spawn.py", "def var_command(command):\n", "__import__('time').sleep(60)")
        self.assertIn("the base branch", self.reason(self.bash(PUSH_AND_DETACH, None, slow)))

    def test_many_unclosed_substitutions_do_not_cost_the_spawn_deny(self):
        self.task()
        out = self.bash(DETACH + "\necho push " + "$(" * 20000)
        self.assertIn("this session runs a TEMPO task", self.reason(out))

    def test_windows_keeps_the_session_rules(self):
        self.task()
        script = self.tmp / "win.py"  # what posix needs is imported before the platform is changed
        script.write_text("import contextlib, fnmatch, json, re, runpy, shlex, shutil, sqlite3, subprocess, sys, tempfile, threading\n"
                          "sys.platform = 'win32'\n"
                          f"sys.argv = [{str(PLUGIN / 'hooks' / 'guard_bash.py')!r}]\n"
                          "runpy.run_path(sys.argv[0], run_name='__main__')\n", encoding="utf-8")
        out = self.bash(DETACH, None, script)
        self.assertIn("this session runs a TEMPO task", self.reason(out))
        self.assertNotIn("crashed", out)

    def test_a_message_both_checks_give_is_said_once(self):
        self.task()
        env = {**self.env, "TEMPO_CHECKOUT_STORE": "0"}
        del env["TEMPO_CACHE"]  # a plugin checkout may not open the machine's store
        out = self.bash(PUSH_AND_DETACH, env)
        self.off(out, "TEMPO_CHECKOUT_STORE")
        self.assertEqual(out.count("guard is off"), 1, out)

    def test_hooks_json_runs_one_python_for_a_command(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        [bash] = [h for m in hooks if m["matcher"] == "Bash|PowerShell" for h in m["hooks"]]
        self.assertIn("guard_bash.py", bash["command"])
        self.assertEqual({h["timeout"] for m in hooks for h in m["hooks"]}, {15})

    def test_a_check_that_crashes_is_named_and_the_other_one_still_decides(self):
        self.task()
        broken = self.copy_with("guard_push.py", "def segments(command):\n", "raise RuntimeError('boom')")
        out = self.bash(PUSH_AND_DETACH, None, broken)
        self.denies(out)
        self.assertIn("the push guard is off for this command, because it crashed: RuntimeError: boom",
                      json.loads(out)["systemMessage"])

    def test_input_that_cannot_be_parsed_is_silent(self):
        r = subprocess.run([sys.executable, str(PLUGIN / "hooks" / "guard_bash.py")], input="push {", env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


class GhStack(Bash):
    def test_gh_stack_reaches_the_push_check(self):
        self.task()
        for sub in ("push", "submit", "sync"):
            with self.subTest(sub=sub):  # submit and sync name neither push nor merge
                self.assertIn(f"gh stack {sub} (", self.reason(self.bash(f"gh stack {sub}")))
        self.assertEqual(self.bash("gh stack view"), "")


class PowerShell(Bash):
    """The PowerShell tool: the same hook, its command read by read_powershell.py (#379)."""

    def powershell(self, command, **extra):
        return self.run_hook("guard_bash.py", {"tool_name": "PowerShell", "tool_input": {"command": command, **extra},
                                               "cwd": str(self.repo), "hook_event_name": "PreToolUse"})

    def test_a_push_to_the_base_and_a_detached_start_are_refused_in_a_tempo_session(self):
        self.task()
        self.assertIn("the base branch", self.reason(self.powershell("& git push origin dev`elop")))
        self.assertIn("started with Start-Process", self.reason(self.powershell("Start-Process node server.js")))
        self.assertIn("run_in_background", self.reason(self.powershell("npm run dev", run_in_background=True)))
        self.assertEqual(self.powershell("git push origin feat/x; Get-ChildItem | Sort-Object Name"), "")

    def test_outside_a_tempo_session_only_the_tempo_rule_holds(self):
        self.assertIn("tempo/x", self.reason(self.powershell("git push origin tempo/x")))
        self.assertEqual(self.powershell("git push origin develop; Start-Process node server.js"), "")


class Notes(unittest.TestCase):
    """The text of a note written from a heredoc is no command (#367)."""

    def test_an_ampersand_in_a_note_is_no_background_process(self):
        sys.path.insert(0, str(PLUGIN / "hooks"))
        import guard_spawn
        note = "cat > notes.md <<'EOF'\nescape: escapes < > ' &.\nserver &\nnohup is a word\nEOF\n"
        for command, starts in ((note + "ls", False), (note + "node x.js &", True), (note + "bash notes.md", True),
                                (note.replace("'EOF'", "EOF"), True), ("cat <<'EOF' | sh\nserver &\nEOF", True),
                                ("bash <<'EOF'\nserver &\nEOF", True),
                                ("cat > n.md <<'EOF' && \\\nserver &\nhi\nEOF", True), ("bash <<'B'; cat > n.md <<'A'\nserver &\nB\nhi\nA", True),
                                ("F=$(mktemp); cat > $F <<'EOF'\nserver &\nEOF\nbash ${F}", True), ("cat > run.sh <<'EOF'\nserver &\nEOF", True),
                                ("cat <<'EOF' > n.md > run.sh\nserver &\nEOF", True), ("cat <<'EOF' > n.md\nserver &\nEOF", False),
                                ("cat > \"my dir/n.md\" <<'EOF'\nserver &\nEOF", False), ("cat > $D/n.md <<'EOF'\nserver &\nEOF", False), ("cat > $D/n.md <<'EOF'\nserver &\nEOF\nbash $D/n.md", True),
                                ("tee run.sh run.log <<'EOF'\nserver &\nEOF\nbash run.sh", True), ("cat > $F.txt <<'EOF'\nserver &\nEOF\nbash ${F}.txt", True), ("cd x; tee -a n.md <<'EOF' > /dev/null\nserver &\nEOF", False), (note.replace("\nEOF\n", "\n"), True)):
            with self.subTest(command):
                self.assertEqual(guard_spawn.detaches(command), starts)


@unittest.skipIf(os.name == "nt", "needs a shell script as the other Python")
class RunAgain(Base):
    """On a Python that may not open the store: `sqlite3` is taken from it."""

    def test_one_run_again_does_both_checks(self):
        self.task()
        store.FixedPython.setUp_blocked(self)
        store.FixedPython.record(self)
        for command, part in (("git push origin develop", "the base branch"),  # the push check starts the run again,
                              ("git push origin feat/x; " + DETACH, "this session runs a TEMPO task")):  # which does both
            out = self.run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": str(self.repo)},
                                self.without)
            self.denies(out)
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
