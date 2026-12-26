"""#269: the fleet registry is shared by every repo, but the watcher (`tempo_fleet.py status --watch`) of a session in
one repo must stay silent about another project's workers and read none of their files, while those workers still
count toward the cap and `--after`.

Driven only through the command line, each side run from its own repo as its own Claude Code session, on the fakes and
the temp registry of test_fleet.Base.

Run: python3 -m unittest <plugin>/tests/test_fleet_scope_repro.py
"""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet  # noqa: E402
import state_seed  # noqa: E402

# Loaded by the watcher's interpreter at startup: it notes every file opened and folder listed under $WATCHED_DIR.
AUDIT = r'''
import os, sys
root, out = os.environ["WATCHED_DIR"], os.environ["WATCHED_LOG"]
fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
def hook(event, args):
    if event in ("open", "os.listdir", "os.scandir") and args and isinstance(args[0], (str, bytes, os.PathLike)):
        p = os.path.abspath(os.fsdecode(args[0]))
        if p == root or p.startswith(root + os.sep):
            os.write(fd, (p + "\n").encode())
sys.addaudithook(hook)
'''


class OtherProjectsWorkers(test_fleet.Base):
    maxDiff = None

    def setUp(self):
        super().setUp()
        self.other = self.tmp / "other-project"
        subprocess.run(["git", "init", "-q", str(self.other)], check=True)
        state_seed.mark_imported()  # an imported machine: no look for old files in every checkout
        # nothing of the session that runs the tests may make the two sides look like one session
        for k in list(self.env):
            if k.startswith(("CLAUDE", "HC_")) and k != "CLAUDE_CONFIG_DIR":
                del self.env[k]

    def fleet_from(self, repo, *args, **env):
        """tempo_fleet.py as the session of `repo` runs it: from that folder, with a session id of its own."""
        r = subprocess.run([test_fleet.PY, str(test_fleet.SCRIPTS / "tempo_fleet.py"), *map(str, args)],
                           capture_output=True, text=True, cwd=repo, timeout=120,
                           env={**self.env, "CLAUDE_CODE_SESSION_ID": f"session-{repo.name}", **env})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def asks(self, repo, key, tid):
        """The worker's session claims a task in `repo` and stops on a question."""
        d = repo / ".tempo" / tid
        self.state("init", d, "--task", tid, "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", fleet=key)
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        return d

    def watch_from(self, repo, looked_at):
        """What the watcher started in `repo` prints, and the paths under `looked_at` it opened or listed."""
        hooks = self.tmp / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "sitecustomize.py").write_text(AUDIT)
        log = self.tmp / f"opened-{time.monotonic_ns()}.txt"
        out = self.fleet_from(repo, "status", "--watch", "--max", "1", PYTHONPATH=str(hooks),
                              WATCHED_DIR=str(looked_at), WATCHED_LOG=str(log))
        self.assertTrue(log.exists(), "the audit hook did not load")
        return out.splitlines(), sorted(set(log.read_text().splitlines()))

    def test_the_watcher_is_silent_about_another_projects_worker_and_reads_none_of_its_files(self):
        self.config("limits:\n  max_parallel_tasks: 1\n")  # this repo's cap

        # another project's session starts two workers there: one asks a question, one keeps running
        self.fleet_from(self.other, "start", "OTHER-1", "--repo", self.other, "--", "their first")
        self.fleet_from(self.other, "start", "OTHER-2", "--repo", self.other, "--", "their second")
        self.asks(self.other, "OTHER-1", "T-901")
        self.set_hc("t1", status="idle")
        self.until("OTHER-1", {"WAITING"})
        self.until("OTHER-2", {"RUNNING"})

        # theirs holds no slot of this repo's cap (#309); --after still waits for it
        out = self.fleet_from(self.repo, "start", "MINE-1", "--repo", self.repo, "--", "my first")
        self.assertNotIn("slot:", out)
        out = self.fleet_from(self.repo, "start", "MINE-2", "--repo", self.repo, "--after", "OTHER-2", "--", "my second")
        self.assertIn("after OTHER-2", out)

        # this repo's own worker that asks is reported with its question, and its files are read
        mine = self.asks(self.repo, "MINE-3", "T-001")
        self.record("MINE-3", status="WAITING", terminal="t9")
        lines, opened = self.watch_from(self.repo, self.repo)
        self.assertTrue(any(x.startswith("MINE-3  WAITING") for x in lines), lines)
        self.assertIn(f"TEMPO WAITING: T-001 TRIAGE {mine.as_posix()}/esc-1.md", lines)
        self.assertIn(str(mine / ".task"), opened)
        first = lines

        # the other project's worker is not: no line about it in either watcher run, and none of its files opened
        lines, opened = self.watch_from(self.repo, self.other)
        told = [x for x in first + lines if "OTHER-" in x or str(self.other) in x]
        self.assertEqual({"printed": told, "opened": opened}, {"printed": [], "opened": []},
                         "the watcher of one repo reported on, or read files of, another project's worker")


if __name__ == "__main__":
    unittest.main()
