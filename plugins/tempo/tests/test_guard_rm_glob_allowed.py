"""Safe shapes and glob variants for the `cd ... && rm -rf <glob>` check in hooks/guard_spawn.py.

The check denies only a recursive rm of an unquoted glob after an earlier cd; everything else passes (#235).

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_rm_glob_allowed.py -v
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


class Base(unittest.TestCase):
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


class GuardRmGlobAllowed(Base):
    def test_safe_shapes_pass_in_a_tempo_session(self):
        self.session()
        cases = [
            "rm -rf /abs/path/scratch",
            "cd r && rm -f out.txt",
            "TEMPO_ALLOW_RM=1 " + ISSUE,
            "cd r && git rm -r --cached x",
            "grep 'rm -rf *' file",
            "cd r && rm -rf 'a*'",
            "rm -rf *",
            "cd /x && rm -rf ${D:?}",
            "cd /x && rm -rf ${D:?}/sub",
            "cd /x && rm -rf ${D:-/tmp/y}",
            "cd /x && rm -rf $D",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "")

    def test_a_mktemp_folder_removed_in_the_same_command_is_denied(self):
        self.session()
        out = self.hook('D=$(mktemp -d) && rm -rf "${D:?}"', TEMPO_OWNER="4242")
        self.assertEqual(json.loads(out or "{}").get("hookSpecificOutput", {}).get("permissionDecision"), "deny", out)

    def test_the_issue_command_passes_with_no_task_registered(self):
        self.assertEqual(self.hook(ISSUE, TEMPO_OWNER="4242"), "")


class DeniedShapes(Base):
    def test_glob_variants_after_a_cd_are_denied(self):
        self.session()
        cases = [
            "cd /tmp/x/T-003 && mkdir -p r && cd r && rm -rf .[!.]* && git init -q .",
            "cd r && rm -rf ./*",
            "cd r && rm -Rf *",
            "cd r && rm --recursive -f *",
            "pushd r && rm -rf *",
            "bash -c 'cd r && rm -rf *'",
            "cd r && bash -c 'rm -rf *'",
            "cd r && eval 'rm -rf *'",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                out = self.hook(cmd, TEMPO_OWNER="4242")
                self.assertNotEqual(out, "", cmd)
                d = json.loads(out)["hookSpecificOutput"]
                self.assertEqual(d["permissionDecision"], "deny")
                self.assertIn("mktemp -d", d["permissionDecisionReason"])
                self.assertIn("TEMPO_ALLOW_RM=1", d["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
