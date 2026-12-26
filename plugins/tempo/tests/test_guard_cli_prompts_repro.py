"""Commands Claude Code stops with a permission prompt that hooks/guard_spawn.py lets through (#307, #257).

Each command below was run in a real `claude -p` session (2.1.355, bypassPermissions) and came back as a permission
denial, so an unattended worker waits on it. The guard runs first and must deny it with a way to rewrite it.

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_cli_prompts_repro.py -v
Everything happens in temp folders, with TEMPO_CACHE pointed at one.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # state_seed.py
import state_seed  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import spread  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"


class GuardCliPrompts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-guard-cli-prompts-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**{k: v for k, v in os.environ.items() if k != "TEMPO_FLEET"},
                    "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "4242", "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_NOTIFY": "0"}
        self.repo = self.tmp / "repo"
        (self.repo / ".tempo").mkdir(parents=True)

    def run_py(self, path, *args, stdin=None):
        r = subprocess.run([sys.executable, str(path), *map(str, args)], capture_output=True, text=True, input=stdin,
                           env=self.env, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def claim(self):
        """Claim a task as the orchestrator does: this registers it to the session, before `init` writes state.json."""
        self.run_py(SCRIPTS / "tempo_state.py", "claim", self.repo / ".tempo")
        spread(self.tmp / "cache", self.env)
        return self.repo / ".tempo" / "T-001"

    def reason(self, command):
        """The guard's deny reason for the command, or None when it lets the command through."""
        out = self.run_py(PLUGIN / "hooks" / "guard_spawn.py",
                          stdin=json.dumps({"tool_input": {"command": command, "run_in_background": False}}))
        d = json.loads(out)["hookSpecificOutput"] if out else {}
        return d["permissionDecisionReason"] if d.get("permissionDecision") == "deny" else None

    def open_task(self):
        state_seed.seed_task(self.claim().parent, self.claim().name, {"status": "RUNNING"})
        # control: the guard acts in this session
        self.assertIsNotNone(self.reason("D=/w/sources; rm $D/*"), "the guard is not active in this session")

    def test_zsh_expansion_flags_are_denied(self):
        self.open_task()
        for cmd in ('for j in ${(f)J}; do javap "$j"; done',
                    "cfg bars --repo /r --critical --final --paths ${(f)P}",
                    "for x in ${(f)f}; do echo \"=== $x\"; grep -v '^import' $x; done"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.reason(cmd), "the guard let a command through that Claude Code prompts for: " + cmd)

    def test_rm_of_a_variable_built_from_another_in_the_same_command_is_denied(self):
        self.open_task()
        cmd = 'Q=/w/qa; for pair in a:b; do n=${pair%%:*}; f="$Q/${pair#*:}.run.txt"; echo "$n"; rm -f "${f:?}"; done'
        reason = self.reason(cmd)
        self.assertIsNotNone(reason, "the guard let a command through that Claude Code prompts for: " + cmd)
        self.assertIn("literal", reason)

    def test_the_rm_rule_applies_from_the_claim_of_the_task(self):
        task = self.claim()
        cmd = f"D={task}/sources; rm $D/*; for i in 1 2; do echo $i; done"
        self.assertIsNotNone(self.reason(cmd), "the guard is off between claim and init: " + cmd)


if __name__ == "__main__":
    unittest.main()
