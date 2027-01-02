"""The scrub of tempo_report.py uses the ticket patterns of every config file that applies to the repo (#423).

Everything happens in a temp folder with its own HOME and XDG_CONFIG_HOME; a fake `gh` says the target is public.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts" / "tempo_report.py"


class TicketPatternsOfEveryConfigFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "ws" / "billing"
        self.package = self.repo / "packages" / "api"
        self.package.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, capture_output=True)
        gh = self.tmp / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text("#!/bin/sh\necho PUBLIC\n", encoding="utf-8")
        gh.chmod(0o755)

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def scrubbed(self, body):
        """The ticket keys `file --dry-run` refuses in `body`, run from the package's folder."""
        body_file = self.tmp / "body.md"
        body_file.write_text(body, encoding="utf-8")
        env = {**os.environ, "HOME": str(self.tmp / "home"), "USERPROFILE": str(self.tmp / "home"),
               "XDG_CONFIG_HOME": str(self.tmp / "xdg"),
               "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        p = subprocess.run([sys.executable, str(SCRIPT), "file", "--title", "QA: left it running", "--body-file",
                            str(body_file), "--target", "o/r", "--repo", str(self.package), "--dry-run"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.stderr, "")
        label = "SCRUB: ticket key: "
        return {line[len(label):] for line in p.stdout.splitlines() if line.startswith(label)}

    def test_keys_of_every_config_file_are_scrubbed(self):
        # lower-case keys: the default shape does not match them, so only the file's own pattern can
        pattern = "task:\n  ticket_pattern: '\\b(%s_\\d+)\\b'\n"
        self.write(self.repo / ".tempo" / "config.yaml", "version: 1\n" + pattern % "repo")
        self.write(self.tmp / "ws" / ".tempo" / "workspace.yaml",
                   "version: 1\nworkspace: {name: w}\nrepos:\n  billing:\n    path: billing\n"
                   "defaults:\n  task:\n    ticket_pattern: '\\b(workspace_\\d+)\\b'\n")
        self.write(self.tmp / "xdg" / "tempo" / "config.yaml", pattern % "user")
        self.write(self.repo / ".tempo" / "config.local.yaml", "version: 1\n" + pattern % "local")
        self.write(self.package / ".tempo" / "config.yaml", "version: 1\n" + pattern % "package")
        keys = {"repo_1", "workspace_2", "user_3", "local_4", "package_5"}
        found = self.scrubbed("QA stopped on " + ", ".join(sorted(keys)))
        self.assertIn("repo_1", found)  # the one file that is read today
        self.assertEqual(keys - found, set(), "ticket keys left in a public report")


if __name__ == "__main__":
    unittest.main()
