"""Tests for the check in hooks/guard_spawn.py that denies a command waiting on a standard input nothing feeds (#285).

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_stdin.py -v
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

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(PLUGIN / "hooks"))
import guard_spawn  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import register  # noqa: E402

# The shape of the command from the issue: a stray `cat >` ahead of the real work.
ISSUE = """cd /repo/.tempo/T-001/qa && P=/plugin/tempo_procs.py; T=/repo/.tempo/T-001
cat > /tmp/dummy 2>/dev/null; S=$(mktemp -d)/h.sh; cat > $S <<'EOF'
echo hi
EOF
python3 $P stop --task $T --label x | tail -1"""

WAITS = [
    ISSUE,
    "cat > f",
    "cat >f",
    "cat >> f 2>&1",
    "cat >| f",
    "cat &> f",
    "cat",
    "cat - > f",
    "cat -n > f",
    "cd x && cat > f",
    "ls | wc -l && cat > f",
    "ls || cat > f",
    "X=1 cat > f",
    "tee f",
    "tee -a f > /dev/null",
    "echo a; tee f",
    "read",
    "read -r X",
    "read -p 'Continue? ' X; echo $X",
    "for f in a b; do echo $f; done; cat > g",
    "for f in a b; do echo $f; done\ncat > g",
    "echo \"$(grep \"a b\" f)\"\ncat > g",
    "echo a # a comment; it's here\ncat > g",
]
PASSES = [
    'gen | { if a; then b; fi; read x; }',
    'while read -r a; do if [ -n "$a" ]; then echo; fi; read -r b; echo $b; done < f',
    'gen | while read -r f; do for x in 1 2; do echo $x; done; cat > "$f"; done',
    "cat f",
    "cat f > g",
    "cat a - > g",
    "cat \"$F\" > g",
    "cat < f > g",
    "cat 2>&1 < f",
    "cat > g < f",
    "cat > g <<'EOF'\nread X\ncat > h\nEOF",
    "cat <<EOF > g\nx\nEOF",
    "cat > g <<< 'x'",
    "echo a | cat > g",
    "echo a 2>&1 | cat > g",
    "echo a |& tee g",
    "echo a |\n  tee g",
    "echo a | tee g | tee h",
    "for f in a b; do echo $f; done | tee g",
    "cat --help",
    "echo a | while read -r l; do echo $l; done",
    "while read -r l; do echo $l; cat > g; done < f",
    "echo a | { read X; cat > g; }",
    "{ cat > g; } < f",
    "(cat > g) < f",
    "echo a | (cat > g)",
    "f() { read X; cat > g; }; echo a | f",
    "X=$(cat <<'EOF'\na\nEOF\n)",
    "read -t 5 X",
    "read -rt 5 X",
    "read -u 3 X",
    "read X < f",
    "read X <<< 'a'",
    "exec < f; cat > g",
    "timeout 5 cat > g",
    "ls | xargs cat > g",
    "echo 'x; cat > g'",
    "echo \"x; read y\"",
    "echo \"$(echo \"a; read b\")\"",
    "git commit -m 'fix: read\ncat > f'",
    "# read the file; cat > f",
    "echo read; grep cat f",
    "git cat-file -p HEAD > g",
    "python3 - <<'PY'\nread\nPY",
    "",
]


class StdinWait(unittest.TestCase):
    def test_a_command_that_waits_is_named(self):
        for c in WAITS:
            with self.subTest(c):
                self.assertIsNotNone(guard_spawn.stdin_wait(c))

    def test_a_fed_command_and_a_mere_mention_pass(self):
        for c in PASSES:
            with self.subTest(c):
                self.assertIsNone(guard_spawn.stdin_wait(c))


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-guard-stdin-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "4242", "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_NOTIFY": "0"}

    def run_py(self, path, *args, stdin=None):
        return subprocess.run([sys.executable, str(path), *args], capture_output=True, text=True, input=stdin, env=self.env)

    def hook(self, command):
        r = self.run_py(PLUGIN / "hooks" / "guard_spawn.py", stdin=json.dumps({"tool_input": {"command": command}}))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_denied_in_a_tempo_session_only(self):
        self.assertEqual(self.hook(ISSUE), "")
        task = self.tmp / "repo" / ".tempo" / "T-001"
        task.mkdir(parents=True)
        (task / "state.json").write_text(json.dumps({"status": "RUNNING"}))
        register(self.tmp / "cache", [task], self.env)
        out = json.loads(self.hook(ISSUE))["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("standard input", out["permissionDecisionReason"])
        self.assertEqual(self.hook("echo a | tee f"), "")


class AgentRule(unittest.TestCase):
    def test_the_agents_that_run_commands_carry_the_stdin_rule(self):
        for name in ("builder", "integrator", "qa", "reproducer"):
            with self.subTest(name):
                self.assertIn("waits on standard input or opens an editor", (PLUGIN / "agents" / f"{name}.md").read_text())


if __name__ == "__main__":
    unittest.main()
