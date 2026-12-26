"""Tests for the `cd ... && rm -rf <glob>` check in hooks/guard_spawn.py.

Claude Code cannot follow a `cd` earlier in the same command, so it stops `rm -rf *` with its
"Dangerous rm operation on '*'" prompt even under bypassPermissions, and an unattended worker waits on it (#235).

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_rm_glob.py -v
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
from session_owner import register  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"

# The command from the issue, as a worker sent it.
ISSUE = "cd /tmp/x/T-003 && mkdir -p r && cd r && rm -rf * && git init -q ."


class GuardRmGlob(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-guard-rm-glob-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "0", "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_NOTIFY": "0"}

    def run_py(self, path, *args, stdin=None, **env):
        return subprocess.run([sys.executable, str(path), *map(str, args)], capture_output=True, text=True,
                              input=stdin, env={**self.env, **env})

    def hook(self, command, **env):
        ti = {"command": command, "run_in_background": False}
        r = self.run_py(PLUGIN / "hooks" / "guard_spawn.py", stdin=json.dumps({"tool_input": ti}), **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def session(self):
        task = self.tmp / "repo" / ".tempo" / "T-001"
        task.mkdir(parents=True)
        (task / "state.json").write_text(json.dumps({"status": "RUNNING"}))
        register(self.tmp / "cache", [task], {**self.env, "TEMPO_OWNER": "4242"})

    def test_cd_then_rm_rf_glob_is_denied_with_a_mktemp_hint_in_a_tempo_session(self):
        self.session()
        # control: the session is one the guard acts in (it already denies a kill by name here)
        self.assertIn('"deny"', self.hook("killall node", TEMPO_OWNER="4242"))
        out =self.hook(ISSUE, TEMPO_OWNER="4242")
        self.assertNotEqual(out, "", "the guard let the issue's `cd ... && rm -rf *` command through: " + ISSUE)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny", ISSUE)
        self.assertIn("mktemp -d", decision["permissionDecisionReason"])
        self.assertIn("literal absolute path", decision["permissionDecisionReason"])
        self.assertNotIn("${D:?}", decision["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
