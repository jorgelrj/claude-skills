"""Tests for the TEMPO panel (hooks/panel/, a Claude Code mod inside the plugin): its packaging, the data contract it
reads from tempo_dash.py, and, when the `claude` CLI is installed, its own TypeScript tests and the plugin validation.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # state_seed.py
import state_seed  # noqa: E402
from unittest import mock

import notify_standin

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
PANEL = PLUGIN / "hooks" / "panel"


class Packaging(unittest.TestCase):
    def test_the_module_sits_beside_the_command_hooks(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(hooks["modules"], ["./panel/register.tsx"])
        self.assertTrue((PLUGIN / "hooks" / hooks["modules"][0]).is_file())
        # the guard hooks stay as they were: the panel adds a module, it replaces nothing
        commands = [h["command"] for group in hooks["hooks"].values() for m in group for h in m["hooks"]]
        for guard in ("guard_bash.py", "guard_write.py", "check_update.py", "tempo_procs.py"):
            self.assertTrue(any(guard in c for c in commands), guard)
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["types"], "./types/index.d.ts")
        self.assertIn("interface PluginState", (PLUGIN / "types" / "index.d.ts").read_text(encoding="utf-8"))

    def test_the_panel_only_reads(self):
        """Its processes are tempo_dash.py list, prs, campaigns and waiting; its actions fill the prompt or copy, never run a stage."""
        src = (PANEL / "register.tsx").read_text(encoding="utf-8")
        self.assertEqual(sorted(set(re.findall(r"python\(\$, \['(\w+)'", src))), ["campaigns", "list", "prs", "waiting"])
        self.assertEqual(src.count("$.process.run("), 1)
        self.assertNotIn("$.prompt.submit", src)
        self.assertNotIn("$.command.run(", src)
        self.assertIn("if (!e.isInteractive) return started", src)
        # hc and tmux fleet workers are interactive: the TEMPO_FLEET marker the fleet sets keeps the panel off there
        self.assertIn("if (await $.env.get('TEMPO_FLEET')) return started", src)
        fleet = (SCRIPTS / "tempo_fleet.py").read_text(encoding="utf-8")
        self.assertIn('"TEMPO_FLEET"', fleet)


class Contract(unittest.TestCase):
    """The keys logic.ts reads from `tempo_dash.py list --json --lite` are still printed."""

    def test_list_lite_prints_what_the_panel_reads(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-panel-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        state_seed.use(self, tmp / "cache")
        d = tmp / "root" / ".tempo" / "T-1"
        state_seed.seed_task(d.parent, d.name, {"task": "T-1", "stage": "QA", "status": "RUNNING", "title": "x",
                                                  "prs": [{"url": "https://github.com/o/a/pull/1"}], "children": {}})
        (d / "qa-r1.md").write_text("## 3 Criteria results\n- AC-1: PASS. ok\n")
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_dash.py"), "list", "--json", "--lite", "--root", str(tmp / "root")],
                           capture_output=True, text=True, env={**os.environ, "TEMPO_CACHE": str(tmp / "cache")})
        self.assertEqual(r.returncode, 0, r.stderr)
        body = json.loads(r.stdout)
        t = body["tasks"][0]
        logic = (PANEL / "logic.ts").read_text(encoding="utf-8")
        keys = set(re.findall(r"\b(?:str|obj|list)\(t\.(\w+)\)", logic))  # str(t.tag), obj(t.state), list(t.issues), ...
        self.assertGreater(len(keys), 8)
        for key in keys:
            self.assertIn(key, t, key)
        for key in ("met", "total", "unmet"):
            self.assertIn(key, t["criteria"])
        self.assertIn("unreadable", body)
        self.assertIn(t["section"], ("needs", "running", "done"))

    def test_campaigns_json_is_an_envelope_on_an_empty_machine(self):
        """The Campaign tab reads `tempo_dash.py campaigns --json`: always {version, at, campaigns}, never a crash."""
        tmp = Path(tempfile.mkdtemp(prefix="tempo-panel-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_dash.py"), "campaigns", "--json"],
                           capture_output=True, text=True, env={**os.environ, "TEMPO_CACHE": str(tmp / "cache")})
        self.assertEqual(r.returncode, 0, r.stderr)
        body = json.loads(r.stdout)
        self.assertEqual((body["version"], body["campaigns"]), (1, []))
        self.assertIsInstance(body["at"], (int, float))


class Ended(unittest.TestCase):
    def test_dashboard_ended_lists_dropped(self):
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        self.assertRegex(page, r"const ENDED = \[[^\]]*'DROPPED'")
        logic = (PANEL / "logic.ts").read_text(encoding="utf-8")
        self.assertRegex(logic, r"\['DONE', 'FAILED', 'ABORTED', 'DROPPED'\]\.includes\(t\.status\)")


class ClaudeCli(unittest.TestCase):
    def setUp(self):
        if not notify_standin.real_tool("claude"):
            self.skipTest("the claude CLI is not installed")

    def run_claude(self, *args):
        r = subprocess.run([notify_standin.real_tool("claude"), "plugin", *args, str(PLUGIN)], capture_output=True, text=True, timeout=300,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr

    def test_the_panel_tests_pass(self):
        code, out = self.run_claude("test")
        self.assertEqual(code, 0, out[-3000:])
        self.assertRegex(out, r"\b0 fail\b")

    def test_the_plugin_validates_without_type_errors(self):
        code, out = self.run_claude("validate")
        self.assertEqual(code, 0, out[-3000:])
        self.assertNotRegex(out, r"error TS\d+")


class ClaudeCliWithAStub(unittest.TestCase):
    def test_the_recording_claude_stub_is_not_taken_for_the_cli(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-panel-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        bindir = tmp / "bin"
        notify_standin.write_stubs(str(bindir), str(tmp / "log.jsonl"))
        notify_standin.write_claude_stub(str(bindir))
        suite = unittest.TestSuite([ClaudeCli("test_the_panel_tests_pass"),
                                    ClaudeCli("test_the_plugin_validates_without_type_errors")])
        result = unittest.TestResult()
        with mock.patch.dict(os.environ, {"PATH": str(bindir)}):
            suite.run(result)
        self.assertEqual((len(result.skipped), result.errors, result.failures), (2, [], []))
        self.assertFalse((bindir / "claude-runs").exists())


if __name__ == "__main__":
    unittest.main()
