"""Tests for tempo_distill.py: which sessions distill may clear, abandoned sessions, apply, archive pruning,
the DUE suggestion and rules.md.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "distill" / "scripts"))
import tempo_distill as td  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

GH = """#!/usr/bin/env python3
import json, os, sys, pathlib
prs = json.loads((pathlib.Path(os.environ["STUB"]) / "prs.json").read_text())
if sys.argv[1:3] == ["pr", "view"] and sys.argv[3] in prs:
    print(json.dumps({"state": prs[sys.argv[3]]})); sys.exit(0)
sys.stderr.write("no pull requests found\\n"); sys.exit(1)
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()  # distill prints real paths (macOS: /var is a link)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "gh").write_text(GH)
        (self.tmp / "bin" / "gh").chmod(0o755)
        self.prs = {}
        self.write_prs()
        self.cache = self.tmp / "cache"
        env = {"STUB": str(self.tmp), "TEMPO_CACHE": str(self.cache), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        r = mock.patch.object(tempo_procs, "HOME_CACHE", self.cache)
        r.start()
        self.addCleanup(r.stop)
        self.repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        self.root = self.repo / ".tempo"
        self.root.mkdir()

    def write_prs(self):
        (self.tmp / "prs.json").write_text(json.dumps(self.prs))

    def task(self, tid, stage="DONE", status="DONE", pr=None, pr_state=None, mode="FULL", parent=None, files=(),
             children=None, root=None):
        d = (root or self.root) / tid
        d.mkdir(parents=True)
        s = {"task": tid, "stage": stage, "status": status, "mode": mode, "pr": pr,
             "children": {k: {"folder": str(v)} for k, v in (children or {}).items()}}
        if pr:
            s["landing"] = {"done": "2026-12-01 09:00"}
        if parent:
            s["parent"] = str(parent if isinstance(parent, Path) else self.root / parent)
        state_seed.seed_task(d.parent, d.name, s)
        for f in files:
            (d / f).write_text("x\n")
        if pr and pr_state:
            self.prs[pr] = pr_state
            self.write_prs()
        return d

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = td.main([*args, "--repo", str(self.repo)])
        return code, out.getvalue()

    def verdicts(self, days=0):
        return {i: (v == "ELIGIBLE", why) for i, _, v, why in td.sessions(self.repo, days)}

    def kinds(self, days):
        return {i: v for i, _, v, _ in td.sessions(self.repo, days)}

    def age(self, d, days):
        """Make every file in d look last written `days` days ago."""
        t = time.time() - days * td.DAY - 60
        for f in [d, *d.rglob("*")]:
            os.utime(f, (t, t))
        state_seed.set_written(d, t, events=True)


class Eligibility(Base):
    def test_only_merged_or_delivered_plans_are_eligible(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-002", pr="https://x/pull/2", pr_state="OPEN")
        self.task("T-003", pr="https://x/pull/3", pr_state="CLOSED")
        self.task("T-004", stage="BUILD", status="RUNNING")
        self.task("T-005", stage="QA", status="ABORTED")
        self.task("T-006", stage="BUILD", status="FAILED")
        self.task("T-007")  # DONE, no PR, full mode: never shipped
        self.task("T-008", stage="PLANNED", status="DONE", mode="PLAN-ONLY")
        self.task("T-009", pr="https://x/pull/9")  # gh does not know it
        v = self.verdicts()
        self.assertEqual({i for i, (ok, _) in v.items() if ok}, {"T-001", "T-008"})
        self.assertIn("PR still OPEN", v["T-002"][1])
        self.assertIn("closed without merge", v["T-003"][1])
        self.assertIn("running", v["T-004"][1])
        self.assertIn("ABORTED", v["T-005"][1])
        self.assertIn("FAILED", v["T-006"][1])
        self.assertIn("no PR", v["T-007"][1])
        self.assertIn("PR state unknown", v["T-009"][1])

    def test_folders_without_state_are_not_sessions(self):
        (self.root / "worktrees").mkdir()
        (self.root / "baselines").mkdir()
        (self.root / "rules.md").write_text("# TEMPO rules\n")
        self.assertEqual(td.sessions(self.repo), [])

    def test_a_task_with_a_worktree_left_is_kept(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", "--detach",
                        str(self.tmp / "wt" / "T-001-wo-01")], check=True)
        ok, why = self.verdicts()["T-001"]
        self.assertFalse(ok)
        self.assertIn("worktree", why)

    def test_a_split_task_goes_with_all_its_slices(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-001-s1", parent="T-001")
        self.task("T-001-s2", parent="T-001")
        v = self.verdicts()
        self.assertTrue(all(ok for ok, _ in v.values()), v)

    def test_one_running_slice_keeps_the_parent_and_every_slice(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-001-s1", parent="T-001")
        self.task("T-001-s2", stage="REVIEW", status="RUNNING", parent="T-001")
        v = self.verdicts()
        self.assertFalse(v["T-001"][0])
        self.assertIn("child T-001-s2", v["T-001"][1])
        self.assertFalse(v["T-001-s1"][0])

    def test_a_second_open_pr_or_an_open_followup_keeps_the_task(self):
        # issue 170: a task with a library PR besides its main one is not finished when the main one merged
        d = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.prs["https://x/pull/2"] = "OPEN"
        self.write_prs()
        s = dict(tempo_state.read(d))
        s["prs"] = [{"url": "https://x/pull/1", "main": True}, {"url": "https://x/pull/2"}]
        state_seed.seed_task(d.parent, d.name, s)
        ok, why = self.verdicts()["T-001"]
        self.assertFalse(ok)
        self.assertIn("PR still OPEN: https://x/pull/2", why)
        self.prs["https://x/pull/2"] = "MERGED"
        self.write_prs()
        self.assertTrue(self.verdicts()["T-001"][0])
        s["followups"] = [{"id": "F-1", "text": "move the pin", "status": "OPEN"}]
        state_seed.seed_task(d.parent, d.name, s)
        self.assertIn("follow-up still open: F-1", self.verdicts()["T-001"][1])

    def test_a_task_whose_only_pr_was_added_with_pr_add_is_not_never_shipped(self):
        d = self.task("T-001")
        s = dict(tempo_state.read(d))
        s["prs"] = [{"url": "https://x/pull/5", "main": False}]
        state_seed.seed_task(d.parent, d.name, s)
        self.prs["https://x/pull/5"] = "OPEN"; self.write_prs()
        ok, why = self.verdicts()["T-001"]
        self.assertEqual((ok, why), (False, "PR still OPEN: https://x/pull/5"))
        self.prs["https://x/pull/5"] = "MERGED"; self.write_prs()
        self.assertIn("not landed yet", self.verdicts()["T-001"][1])  # no landing ran since the merge
        s["prs"][0]["state"] = "MERGED"  # an older TEMPO recorded it, with no landing record
        state_seed.seed_task(d.parent, d.name, s)
        self.assertTrue(self.verdicts()["T-001"][0])

    def test_a_merged_task_waits_for_its_landing(self):
        d = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.assertTrue(self.verdicts()["T-001"][0])
        tempo_state.change(d, lambda s: s.update(landing={"next": 1, "prs": {}}))  # its ticket is still to move, say
        self.assertEqual(self.verdicts()["T-001"], (False, "PR merged, but not landed yet (its ticket, local docs or branches): run /tempo:cleanup"))
        tempo_state.change(d, lambda s: s.update(flow="QA"))
        self.assertTrue(self.verdicts()["T-001"][0])

    def test_slices_of_an_open_pr_are_kept(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="OPEN")
        self.task("T-001-s1", parent="T-001")
        self.assertFalse(self.verdicts()["T-001-s1"][0])

    def test_a_workspace_task_waits_for_every_repo_pr(self):
        other = self.tmp / "api" / ".tempo"
        self.task("AV-1", pr="https://x/pull/7", pr_state="MERGED", root=other, parent=self.root / "W-1")
        self.task("AV-1", pr="https://x/pull/8", pr_state="OPEN", root=self.tmp / "web" / ".tempo",
                  parent=self.root / "W-1")
        self.task("W-1", children={"api": other / "AV-1", "web": self.tmp / "web" / ".tempo" / "AV-1"})
        ok, why = self.verdicts()["W-1"]
        self.assertFalse(ok)
        self.assertIn("child web is kept: PR still OPEN", why)
        self.prs["https://x/pull/8"] = "MERGED"
        self.write_prs()
        self.assertEqual(self.verdicts()["W-1"], (True, "done, every child shipped"))
        self.task("AV-1", stage="BUILD", status="ABORTED", root=self.tmp / "db" / ".tempo", parent=self.root / "W-1")
        s = dict(tempo_state.read(self.root / "W-1"))
        s["children"]["db"] = {"folder": str(self.tmp / "db" / ".tempo" / "AV-1"), "dropped": True}
        s["children"]["ui"] = {"folder": None, "dropped": True}  # a dependent dropped before it was registered
        state_seed.seed_task(self.root, "W-1", s)
        self.assertEqual(self.verdicts()["W-1"], (True, "done, every child shipped"))

    def test_list_prints_sources_for_eligible_sessions(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED", files=("decisions.md", "esc-1.md", "spec.md"))
        self.task("T-002", stage="BUILD", status="RUNNING")
        code, out = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn("ELIGIBLE T-001 done, PR merged", out)
        self.assertIn("decisions.md", out)
        self.assertIn("esc-1.md", out)
        self.assertNotIn("spec.md", out)
        self.assertIn("KEPT T-002 running", out)
        self.assertIn("TOTAL: 1 eligible, 0 abandoned, 1 kept", out)

    def test_list_names_corrections_and_learned_lines(self):
        d = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED", files=("decisions.md", "findings-ext-1.md",
                                                                                 "findings-ci-2.md"))
        (d / "ci").mkdir()
        (d / "ci" / "round-1.md").write_text("x")
        (d / "ci" / "reviews.md").write_text("x")
        (d / "ci" / "reviews-read.txt").write_text("x")
        (d / "qa-r1.md").write_text("# QA Report: T-001 / R1\n\n## 6 Result\nFAIL. AC-2 failed.\n\n## Learned\n"
                                    "- Seed with `make seed-qa`, not `make seed`.\n")
        (d / "qa-r2.md").write_text("# QA Report: T-001 / R2\n\n## 6 Result\nPASS.\n\n## Learned\n- NIL\n")
        (d / "report-01.md").write_text("# Work Report: T-001 / WO-01\n## 7 Commits\n- abc x\n\n## Learned\n"
                                        "- The api tests need `docker compose up db` first.\n"
                                        "- seed with `make seed-qa`, not `make seed`\n")
        self.task("T-002", stage="BUILD", status="RUNNING", files=("findings-ext-1.md",))
        code, out = self.run_cli("list")
        self.assertEqual(code, 0)
        line = next(l for l in out.splitlines() if l.startswith("  CORRECTIONS:"))
        for f in ("findings-ext-1.md", "findings-ci-2.md", "ci/round-1.md", "ci/reviews.md", "qa-r1.md"):
            self.assertIn(str(d / f), line)
        self.assertNotIn("qa-r2.md", line)  # a passing round corrected nothing
        self.assertNotIn("reviews-read.txt", line)
        learned = [l for l in out.splitlines() if l.startswith("  LEARNED:")]
        self.assertEqual(learned, ["  LEARNED: Seed with `make seed-qa`, not `make seed`.  (qa-r1.md)",
                                   "  LEARNED: The api tests need `docker compose up db` first.  (report-01.md)"])
        self.assertEqual(out.count("CORRECTIONS:"), 1)  # a kept session lists none
        row = next(r for r in json.loads(self.run_cli("list", "--json")[1]) if r["id"] == "T-001")
        self.assertIn("ci/round-1.md", row["corrections"])
        self.assertEqual(row["learned"][1], {"text": "The api tests need `docker compose up db` first.", "file": "report-01.md"})

    def test_a_session_with_nothing_sent_back_prints_no_extra_lines(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED", files=("decisions.md",))
        out = self.run_cli("list")[1]
        self.assertNotIn("CORRECTIONS:", out)
        self.assertNotIn("LEARNED:", out)


class Apply(Base):
    def test_refuses_a_kept_task_and_changes_nothing(self):
        a = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        b = self.task("T-002", pr="https://x/pull/2", pr_state="OPEN")
        code, out = self.run_cli("apply", "--task", "T-001", "--task", "T-002", "--delete")
        self.assertEqual(code, 1)
        self.assertIn("REFUSED T-002", out)
        self.assertTrue(a.exists() and b.exists())

    def test_delete(self):
        a = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        code, out = self.run_cli("apply", "--task", "T-001", "--delete")
        self.assertEqual(code, 0)
        self.assertIn("DELETED T-001", out)
        self.assertFalse(a.exists())

    def test_the_only_copy_of_a_file_is_archived_and_never_deleted(self):
        d = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED", files=("spec.md",))
        (d / "worktree-files" / "wt").mkdir(parents=True)
        (d / "worktree-files" / "wt" / ".env").write_text("KEY=1\n")
        self.assertIn(f"  SAVED: {d / 'worktree-files/wt/.env'}\n", self.run_cli("list")[1])
        code, out = self.run_cli("apply", "--task", "T-001", "--delete")
        dest = self.root / "archive" / "T-001"
        self.assertEqual((code, out), (0, f"ARCHIVED T-001 -> {dest} (not deleted: it holds the only copy of worktree-files/wt/.env)\n"))
        self.assertEqual((dest / "worktree-files" / "wt" / ".env").read_text(), "KEY=1\n")

    def test_archive_never_overwrites(self):
        (self.root / "archive" / "T-001").mkdir(parents=True)
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED", files=("decisions.md",))
        code, out = self.run_cli("apply", "--task", "T-001", "--archive")
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "archive" / "T-001-2" / "decisions.md").exists())
        self.assertFalse((self.root / "T-001").exists())

    def records(self):
        return sorted(map(str, tempo_state.folders()))

    def test_delete_and_archive_leave_the_task_list(self):
        a = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        b = self.task("T-002", pr="https://x/pull/2", pr_state="MERGED")
        c = self.task("T-003", pr="https://x/pull/3", pr_state="OPEN")
        self.assertEqual(len(self.records()), 3)
        self.assertEqual(self.run_cli("apply", "--task", "T-001", "--delete")[0], 0)
        self.assertEqual(self.run_cli("apply", "--task", "T-002", "--archive")[0], 0)
        self.assertEqual(self.records(), [str(c.resolve())])  # the kept task stays in the list
        self.assertEqual(tempo_state.prune(write=False), [])  # the deleted one is never reported as gone
        self.assertEqual(tempo_state.read(self.root / "archive" / "T-002")["status"], "DONE")
        self.assertEqual(list(tempo_procs.registry()), [tempo_procs.tag(c)])

    def test_an_archived_folder_with_old_files_that_no_import_took_is_not_deleted(self):
        kept = self.repo / ".tempo" / "archive" / "T-900"
        kept.mkdir(parents=True)
        (kept / ".archived").write_text("2020-01-01T00:00:00Z\n")
        (kept / "state.json").write_text("{")
        skipped = {}
        self.assertNotIn("T-900", dict(td.old_archives(self.repo, 30, skipped)[0]))
        self.assertIsInstance(skipped["T-900"], tempo_state.NotImported)

    def test_archive_folder(self):
        (self.root / "archive" / "T-001").mkdir(parents=True)
        a = self.task("T-001", files=("decisions.md",))
        other = self.task("T-002")
        tempo_state.add_event(a, ev="note")
        dest = td.archive_folder(self.repo, a)
        self.assertEqual(dest.resolve(), (self.root / "archive" / "T-001-2").resolve())
        self.assertEqual(td.archive_folder(self.repo, self.task("T-001")).name, "T-001-3")
        self.assertTrue((dest / "decisions.md").exists())
        self.assertEqual(tempo_state.read(dest)["task"], "T-001")
        self.assertTrue((dest / td.STAMP).read_text().strip().endswith("Z"))
        self.assertFalse(a.exists())
        self.assertEqual(self.records(), [str(other.resolve())])

    def test_an_archived_task_keeps_its_row_state_and_events_at_the_new_folder(self):
        a = self.task("T-001")
        tempo_state.add_event(a, ev="note")
        with tempo_state._backend().read() as db:
            uid = state_seed._task(db, a)
        dest = td.archive_folder(self.repo, a)
        with tempo_state._backend().read() as db:
            self.assertEqual(state_seed._task(db, dest), uid)  # the move recorded its place
        self.assertEqual([e["ev"] for e in tempo_state.events(dest)], ["note"])

    def test_archive_folder_move_fails_keeps_the_row(self):
        a = self.task("T-001", files=("decisions.md",))
        before = self.records()
        out = io.StringIO()
        with mock.patch.object(td.shutil, "move", side_effect=OSError("disk full")), redirect_stdout(out):
            with self.assertRaises(OSError):
                td.archive_folder(self.repo, a)
        self.assertIn("FAILED T-001: disk full", out.getvalue())
        self.assertTrue(a.exists())
        self.assertEqual(self.records(), before)
        self.assertEqual(tempo_state.read(a)["task"], "T-001")

    def test_archive_folder_stamp_fails_leaves_the_task_archived(self):
        a = self.task("T-001")
        out = io.StringIO()
        with mock.patch.object(Path, "write_text", side_effect=OSError("read-only")), redirect_stdout(out):
            with self.assertRaises(OSError):
                td.archive_folder(self.repo, a)
        self.assertIn("FAILED T-001", out.getvalue())
        self.assertIn("archive", out.getvalue())
        self.assertFalse(a.exists())
        self.assertEqual(tempo_state.read(self.root / "archive" / "T-001")["task"], "T-001")
        self.assertEqual(self.records(), [])
        self.assertEqual(tempo_state.prune(write=False), [])

    def test_apply_archive_goes_on_after_a_failed_move(self):
        a = self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        b = self.task("T-002", pr="https://x/pull/2", pr_state="MERGED")
        real = shutil.move

        def move(src, dst):
            if Path(src).name == "T-001":
                raise OSError("busy")
            return real(src, dst)
        with mock.patch.object(td.shutil, "move", side_effect=move):
            code, out = self.run_cli("apply", "--task", "T-001", "--task", "T-002", "--archive")
        self.assertEqual(code, 1)
        self.assertIn("FAILED T-001: busy", out)
        self.assertIn("ARCHIVED T-002", out)
        self.assertTrue(a.exists())
        self.assertFalse(b.exists())

    def test_apply_works_with_no_registry(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.assertEqual(self.run_cli("apply", "--task", "T-001", "--delete")[0], 0)
        self.assertFalse((self.cache / "tasks").exists())

    def dropped_with_worker(self, status):
        """T-x DROPPED with `fleet: K-1`, its files 20 days old, and a parked fleet record K-1 in `status`."""
        d = self.task("T-x", status="DROPPED")
        s = dict(tempo_state.read(d))
        s.update(fleet="K-1", dropped={"why": "done elsewhere"})
        state_seed.seed_task(d.parent, d.name, s)
        self.age(d, 20)
        fleet = self.cache / "fleet"
        fleet.mkdir(parents=True)
        now = time.time()
        rec = {"key": "K-1", "cwd": str(self.repo), "repo": str(self.repo), "created": now - 30 * td.DAY, "status": status,
               "reason": "a question", "task": "T-x", "request": "r", "flow": "FEATURE", "backend": "headless",
               "supervisor_pid": None, "runs": [{"start": now - 9, "end": now - 5}], "fleet": {}}
        state_seed.seed_record("fleet", "K-1", rec)
        return d, fleet

    def apply_cli(self):
        env = {**os.environ, "TEMPO_CACHE": str(self.cache), "TEMPO_NOTIFY": "0", "TEMPO_FLEET_NOTIFY": "0"}
        return subprocess.run([sys.executable, str(Path(td.__file__)), "apply", "--repo", str(self.repo), "--abandoned", "T-x",
                               "--abandoned-after", "1", "--archive"], capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=120)

    def test_apply_archive_settles_the_fleet_worker_of_a_dropped_task(self):
        d, fleet = self.dropped_with_worker("WAITING")
        r = self.apply_cli()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ARCHIVED T-x -> ", r.stdout)
        rec = state_seed.read_record("fleet", "K-1")
        self.assertEqual((rec["status"], rec["reason"]), ("ABORTED", "dropped: done elsewhere"))
        self.assertTrue(rec.get("ended"))
        self.assertEqual([r["key"] for r in state_seed.read_records("ledger").values()], ["K-1"])
        self.assertFalse(d.exists())

    def test_apply_archive_keeps_a_dropped_folder_whose_fleet_worker_is_not_ended(self):
        d, fleet = self.dropped_with_worker("RELAUNCH")
        before = state_seed.read_record("fleet", "K-1")
        r = self.apply_cli()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NOT-ARCHIVED T-x: fleet worker K-1 RELAUNCH", r.stdout)
        self.assertTrue(d.exists())
        self.assertEqual(self.records(), [str(d.resolve())])
        rec, old = state_seed.read_record("fleet", "K-1"), before
        self.assertEqual((rec["status"], rec["reason"]), (old["status"], old["reason"]))
        self.assertEqual(state_seed.read_records("ledger"), {})

    def test_distill_imports_neither_procs_nor_fleet(self):
        import re
        src = Path(td.__file__).read_text()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+tempo_(procs|fleet)\b", src, re.M))

    def test_unknown_task_is_refused(self):
        code, out = self.run_cli("apply", "--task", "T-404", "--delete")
        self.assertEqual(code, 1)
        self.assertIn("no such session", out)


class Abandoned(Base):
    def unshipped(self):
        return [self.task("T-003", pr="https://x/pull/3", pr_state="CLOSED"),
                self.task("T-005", stage="QA", status="ABORTED"),
                self.task("T-006", stage="BUILD", status="FAILED"),
                self.task("T-007")]

    def test_old_unshipped_sessions_are_abandoned_only_past_the_age(self):
        old = self.unshipped()
        for d in old:
            self.age(d, 40)
        self.age(self.task("T-002", pr="https://x/pull/2", pr_state="OPEN"), 400)
        self.age(self.task("T-004", stage="BUILD", status="RUNNING"), 400)
        self.age(self.task("T-009", pr="https://x/pull/9"), 400)  # gh does not know it
        self.task("T-010", stage="BUILD", status="FAILED")  # failed today
        k = self.kinds(30)
        self.assertEqual({i for i, v in k.items() if v == "ABANDONED"}, {"T-003", "T-005", "T-006", "T-007"})
        self.assertEqual({i for i, v in k.items() if v == "KEPT"}, {"T-002", "T-004", "T-009", "T-010"})
        self.assertEqual(set(self.kinds(0).values()), {"KEPT"})  # 0: never offered
        self.assertEqual(self.kinds(41)["T-006"], "KEPT")
        _, why = self.verdicts(30)["T-006"]
        self.assertIn("FAILED", why)
        self.assertIn("idle 40 days", why)

    def test_dropped_is_abandoned(self):
        d = self.task("T-001", stage="BUILD", status="DROPPED")
        st = dict(tempo_state.read(d))
        st["dropped"] = {"why": "done elsewhere"}
        state_seed.seed_task(d.parent, d.name, st)
        self.age(d, 20)
        v, why = [(v, w) for i, _, v, w in td.sessions(self.repo, 1) if i == "T-001"][0]
        self.assertEqual(v, "ABANDONED")
        self.assertEqual(why, "dropped: done elsewhere; idle 20 days")
        v, why = [(v, w) for i, _, v, w in td.sessions(self.repo, 30) if i == "T-001"][0]
        self.assertEqual((v, why), ("KEPT", "dropped: done elsewhere"))
        self.assertIn("ABANDONED T-001 dropped: done elsewhere; idle 20 days", self.run_cli("list", "--abandoned-after", "1")[1])
        self.assertEqual(set(self.kinds(0).values()), {"KEPT"})

    def test_a_worktree_keeps_an_abandoned_task(self):
        d = self.task("T-006", stage="BUILD", status="FAILED")
        self.age(d, 40)
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", "--detach",
                        str(self.tmp / "wt" / "T-006-wo-01")], check=True)
        self.assertEqual(self.kinds(30)["T-006"], "KEPT")

    def test_slices_of_an_abandoned_parent_are_abandoned(self):
        self.age(self.task("T-001", stage="BUILD", status="FAILED"), 40)
        self.task("T-001-s1", parent="T-001")
        k = self.kinds(30)
        self.assertEqual(k, {"T-001": "ABANDONED", "T-001-s1": "ABANDONED"})
        self.assertIn("parent T-001 is abandoned", self.verdicts(30)["T-001-s1"][1])

    def test_a_running_slice_keeps_an_abandoned_parent(self):
        self.age(self.task("T-001", stage="BUILD", status="FAILED"), 40)
        self.task("T-001-s1", stage="BUILD", status="RUNNING", parent="T-001")
        self.assertEqual(set(self.kinds(30).values()), {"KEPT"})

    def test_list_shows_abandoned_with_sources(self):
        self.age(self.task("T-006", stage="BUILD", status="FAILED", files=("decisions.md", "esc-1.md")), 40)
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        code, out = self.run_cli("list", "--abandoned-after", "30")
        self.assertEqual(code, 0)
        self.assertIn("ABANDONED T-006 status FAILED", out)
        self.assertIn("esc-1.md", out.split("ABANDONED T-006")[1])
        self.assertIn("TOTAL: 1 eligible, 1 abandoned, 0 kept", out)
        self.assertIn("KEPT T-006", self.run_cli("list")[1])
        rows = json.loads(self.run_cli("list", "--abandoned-after", "30", "--json")[1])
        self.assertEqual({r["id"]: r["verdict"] for r in rows}, {"T-001": "ELIGIBLE", "T-006": "ABANDONED"})

    def test_apply_needs_the_abandoned_flag_for_each_one(self):
        d = self.task("T-006", stage="BUILD", status="FAILED")
        self.age(d, 40)
        code, out = self.run_cli("apply", "--task", "T-006", "--abandoned-after", "30", "--archive")
        self.assertEqual(code, 1)
        self.assertIn("REFUSED T-006", out)
        code, out = self.run_cli("apply", "--abandoned", "T-006", "--archive")
        self.assertEqual(code, 1)
        self.assertIn("--abandoned-after", out)
        code, out = self.run_cli("apply", "--abandoned", "T-006", "--abandoned-after", "30", "--delete")
        self.assertEqual(code, 1)
        self.assertIn("never deleted", out)
        self.assertTrue(d.exists())
        code, out = self.run_cli("apply", "--abandoned", "T-006", "--abandoned-after", "30", "--archive")
        self.assertEqual(code, 0, out)
        self.assertTrue(tempo_state.is_task(self.root / "archive" / "T-006"))
        self.assertFalse(d.exists())

    def test_apply_refuses_an_abandoned_task_that_came_back(self):
        d = self.task("T-006", stage="BUILD", status="FAILED")
        self.age(d, 40)
        (d / "decisions.md").write_text("resumed today\n")
        code, out = self.run_cli("apply", "--abandoned", "T-006", "--abandoned-after", "30", "--archive")
        self.assertEqual(code, 1)
        self.assertIn("REFUSED T-006", out)
        self.assertTrue(d.exists())


class Idle(Base):
    def test_the_marker_and_the_folder_own_time_are_no_activity(self):
        d = self.task("T-001", stage="BUILD", status="FAILED", files=("task.md",))
        self.age(d, 40)
        os.utime(d / ".task")
        os.utime(d)
        self.assertEqual(td.idle_days(d), 40)
        tempo_state.add_event(d, ev="note")
        self.assertEqual(td.idle_days(d), 0)

    def test_a_process_row_is_activity(self):
        d = self.task("T-001", stage="BUILD", status="FAILED")
        self.age(d, 40)
        tempo_state.change_procs(d, lambda rows: rows.append({"label": "db", "pid": 0}))
        self.assertEqual(td.idle_days(d), 0)


class HomeFolder(Base):
    def test_the_tasks_of_a_home_that_is_a_repo_are_archived_beside_the_store(self):
        home = self.repo
        os.environ.pop("TEMPO_CACHE")
        env = mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home), "TEMPO_CHECKOUT_STORE": "1"})
        env.start()
        self.addCleanup(env.stop)
        r = mock.patch.object(tempo_procs, "HOME_CACHE", home / ".cache" / "tempo")
        r.start()
        self.addCleanup(r.stop)
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-002", pr="https://x/pull/2", pr_state="MERGED")
        store = home / ".tempo" / "tempo.db"
        self.assertTrue(store.is_file())
        self.assertEqual(sorted(self.verdicts()), ["T-001", "T-002"])
        self.assertEqual(self.run_cli("apply", "--task", "T-001", "--archive")[0], 0)
        self.assertEqual(self.run_cli("apply", "--task", "T-002", "--delete")[0], 0)
        self.assertEqual(self.run_cli("archive", "--days", "1")[0], 0)
        self.assertTrue(store.is_file())
        self.assertEqual(tempo_state.read(home / ".tempo" / "archive" / "T-001")["task"], "T-001")


class NotReadable(Base):
    """A folder whose state the store cannot give stays in its group as KEPT: no parent or slice of it is cleared."""

    def old(self, tid, root=None):
        """A running task an older TEMPO wrote, which the store does not know."""
        d = (root or self.root) / tid
        d.mkdir(parents=True)
        (d / "state.json").write_text(json.dumps({"task": tid, "stage": "BUILD", "status": "RUNNING"}), encoding="utf-8")
        return d

    def assert_kept(self, *ids):
        kinds = self.kinds(1)
        self.assertEqual({i: kinds[i] for i in ids}, {i: "KEPT" for i in ids})
        for tid in ids:
            code, out = self.run_cli("apply", "--task", tid, "--delete")
            self.assertEqual(code, 1, out)
            self.assertIn(f"REFUSED {tid}: ", out)
            self.assertTrue((self.root / tid).is_dir())

    def test_a_slice_of_a_parent_that_is_not_imported(self):
        self.task("T-002", parent="T-009")
        self.task("T-002-s1", parent="T-002")
        self.old("T-009")
        self.assert_kept("T-002", "T-002-s1")
        out = self.run_cli("list")[1]
        self.assertIn("NOT IMPORTED: ", out)
        self.assertNotIn("KEPT T-009", out)
        self.assertNotIn("ELIGIBLE T-009", out)

    def test_the_parent_and_other_slices_of_a_slice_that_is_not_imported(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-001-s1", parent="T-001")
        self.old("T-001-s2")
        self.assert_kept("T-001", "T-001-s1")

    def test_a_child_the_parent_lists_and_the_levels_above(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-002", parent="T-001", pr="https://x/pull/2", pr_state="MERGED",
                  children={"api": self.root / "API-7"})
        self.old("API-7")
        self.assert_kept("T-001", "T-002")

    def test_a_parent_whose_state_cannot_be_read(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-002", parent="T-001")
        state_seed.break_state(self.root / "T-001")
        self.assert_kept("T-002")
        why = self.verdicts(1)["T-001"][1]
        self.assertNotIn("state.json", why)
        self.assertIn("cannot be read", why)

    def test_a_copy_of_a_parent_and_a_parent_in_another_checkout(self):
        first = self.task("T-009")
        self.task("T-002", parent="T-007")
        shutil.copytree(first, self.root / "T-007")
        theirs = self.old("W-1", root=self.tmp / "ws" / ".tempo")
        self.task("T-003", parent=theirs)
        self.assert_kept("T-002", "T-003")

    def test_a_workspace_child_that_is_not_imported_keeps_the_parent(self):
        other = self.old("AV-1", root=self.tmp / "api" / ".tempo")
        self.task("W-1", children={"api": other})
        self.assertEqual(self.kinds(1)["W-1"], "KEPT")
        self.assertIn("child api is kept: NOT IMPORTED: ", self.verdicts()["W-1"][1])


class ArchivedChildren(Base):
    def test_a_child_in_the_archive_keeps_no_finished_parent(self):
        other = self.tmp / "api" / ".tempo" / "archive"
        self.task("AV-1", stage="BUILD", status="ABORTED", root=other, parent=self.root / "W-1")
        self.task("AV-2", pr="https://x/pull/8", pr_state="MERGED", root=self.tmp / "web" / ".tempo",
                  parent=self.root / "W-1")
        self.task("W-1", children={"api": other / "AV-1", "web": self.tmp / "web" / ".tempo" / "AV-2"})
        self.assertEqual(self.verdicts()["W-1"], (True, "done, every child shipped"))

    def test_the_fleet_command_of_an_apply_starts_no_import(self):
        state_seed.seed_record("fleet", "K-1", {"key": "K-1", "status": "WAITING", "task_dir": str(self.root / "T-001")})
        with mock.patch.object(td.subprocess, "run") as run:
            td.fleet_block(self.root / "T-001", {"fleet": "K-1"})
        self.assertEqual(run.call_args.kwargs["env"].get("TEMPO_NO_IMPORT"), "1")


class Archive(Base):
    def test_a_store_that_cannot_record_the_place_loses_no_archive(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        with mock.patch.object(tempo_state, "_move", side_effect=tempo_state.StoreError("the database is busy")):
            code, out = self.run_cli("apply", "--task", "T-001", "--archive")
        dest = self.root / "archive" / "T-001"
        self.assertEqual(code, 0, out)
        self.assertIn(f"ARCHIVED T-001 -> {dest.resolve()}", out)
        self.assertIn("could not record the new place yet", out)
        self.assertIn("the database is busy", out)
        self.assertTrue((dest / td.STAMP).is_file())
        self.assertEqual(tempo_state.tasks(self.repo), [])  # the next list records it
        self.assertEqual(tempo_state.prune(write=False), [])
        self.assertEqual(tempo_state.read(dest)["task"], "T-001")

    def test_lock_files_are_no_activity(self):
        d = self.task("T-001", stage="BUILD", status="FAILED")
        self.age(d, 40)
        for name in (".state.lock", ".procs.lock"):
            (d / name).write_text("", encoding="utf-8")
        self.assertEqual(td.idle_days(d), 40)


class ArchivePrune(Base):
    def archive(self, tid, days):
        self.task(tid, pr=f"https://x/pull/{tid}", pr_state="MERGED", files=("decisions.md",))
        self.assertEqual(self.run_cli("apply", "--task", tid, "--archive")[0], 0)
        d = self.root / "archive" / tid
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * td.DAY - 60))
        (d / td.STAMP).write_text(stamp + "\n")
        return d

    def test_lists_and_deletes_only_old_archives(self):
        old = self.archive("T-001", 100)
        new = self.archive("T-002", 5)
        legacy = self.root / "archive" / "T-000"  # archived before the stamp existed
        legacy.mkdir()
        state_seed.seed_task(legacy.parent, legacy.name, {})
        self.age(legacy, 200)
        code, out = self.run_cli("archive", "--days", "90")
        self.assertEqual(code, 0)
        self.assertIn("OLD T-001 100d", out)
        self.assertIn("OLD T-000 200d", out)
        self.assertNotIn("T-002", out)
        self.assertIn("TOTAL: 3 archived, 2 older than 90 days", out)
        code, out = self.run_cli("archive", "--days", "90", "--delete", "T-001", "T-002")
        self.assertEqual(code, 1)
        self.assertIn("REFUSED T-002: archived under 90 days ago", out)
        self.assertTrue(old.exists() and new.exists())
        code, out = self.run_cli("archive", "--days", "90", "--delete", "T-001", "T-000")
        self.assertEqual(code, 0)
        self.assertFalse(old.exists() or legacy.exists())
        self.assertTrue(new.exists())

    def test_refuses_names_outside_the_archive(self):
        self.archive("T-001", 100)
        for bad in ("../T-001", "..", "T-404"):
            code, out = self.run_cli("archive", "--days", "90", "--delete", bad)
            self.assertEqual(code, 1, bad)
            self.assertIn("not in .tempo/archive", out)
        self.assertTrue(self.root.exists())

    def test_zero_turns_pruning_off(self):
        self.archive("T-001", 1000)
        self.assertIn("PRUNING-OFF", self.run_cli("archive", "--days", "0")[1])
        self.assertEqual(self.run_cli("archive", "--days", "0", "--delete", "T-001")[0], 1)
        self.assertTrue((self.root / "archive" / "T-001").exists())

    def test_no_archive_folder(self):
        self.assertIn("TOTAL: 0 archived, 0 older than 90 days", self.run_cli("archive", "--days", "90")[1])


class Due(Base):
    def test_threshold_mark_and_reset(self):
        self.task("T-001", pr="https://x/pull/1", pr_state="MERGED")
        self.task("T-002", pr="https://x/pull/2", pr_state="MERGED")
        self.assertIn("NOT-DUE", self.run_cli("due", "--threshold", "3")[1])
        self.assertIn("NOT-DUE", self.run_cli("due", "--threshold", "0")[1])
        self.assertIn("DISTILL: DUE 2 finished sessions", self.run_cli("due", "--threshold", "2")[1])
        self.run_cli("due", "--mark")
        self.assertIn("NOT-DUE", self.run_cli("due", "--threshold", "2")[1])  # suggested once per pile
        self.run_cli("apply", "--task", "T-001", "--delete")
        self.task("T-003", pr="https://x/pull/3", pr_state="MERGED")
        self.assertIn("DUE 2", self.run_cli("due", "--threshold", "2")[1])  # apply cleared the mark

    def test_running_tasks_do_not_count(self):
        self.task("T-001", stage="BUILD", status="RUNNING")
        self.task("T-002", pr="https://x/pull/2", pr_state="OPEN")
        self.assertIn("NOT-DUE", self.run_cli("due", "--threshold", "1")[1])


class Rules(Base):
    def test_add_show_dedup_drop(self):
        self.assertIn("RULES: NONE", self.run_cli("rules", "show")[1])
        code, out = self.run_cli("rules", "add", "--text", "Never mock the database in integration tests.",
                                 "--from", "AV-12")
        self.assertEqual(code, 0)
        code, out = self.run_cli("rules", "add", "--text", "  never MOCK the database in integration tests  ")
        self.assertEqual(code, 3)
        self.assertIn("DUPLICATE: rule 1", out)
        self.run_cli("rules", "add", "--text", "Use pnpm, not npm.")
        out = self.run_cli("rules", "show")[1]
        self.assertIn("1. Never mock the database in integration tests.  (from AV-12)", out)
        self.assertIn("2. Use pnpm, not npm.", out)
        self.assertEqual(self.run_cli("rules", "drop", "1")[0], 0)
        out = self.run_cli("rules", "show")[1]
        self.assertEqual(out.strip(), "1. Use pnpm, not npm.")
        text = (self.root / "rules.md").read_text()
        self.assertTrue(text.startswith("# TEMPO rules\n"))
        self.assertIn("Edit it with `rules add`, `rules edit` and `rules drop`.", text)  # every way it is edited

    def test_edit_corrects_a_rule_in_place(self):
        self.run_cli("rules", "add", "--text", "Run the API tests with `make test`.", "--from", "AV-1")
        self.run_cli("rules", "add", "--text", "Use pnpm, not npm.")
        code, out = self.run_cli("rules", "edit", "1", "--text", "Run the API tests with `make test-api`, never `npm test`.")
        self.assertEqual(code, 0)
        self.assertIn("EDITED 1. Run the API tests with `make test-api`, never `npm test`.  (from AV-1)", out)
        self.assertIn("(was: Run the API tests with `make test`.  (from AV-1))", out)
        show = self.run_cli("rules", "show")[1].strip().splitlines()
        self.assertEqual(show, ["1. Run the API tests with `make test-api`, never `npm test`.  (from AV-1)",
                                "2. Use pnpm, not npm."])  # one line, same place: no duplicate appended
        self.assertIn("(from AV-9)", self.run_cli("rules", "edit", "2", "--text", "Use pnpm.", "--from", "AV-9")[1])

    def test_edit_refuses_what_add_refuses(self):
        self.run_cli("rules", "add", "--text", "Use pnpm, not npm.")
        self.run_cli("rules", "add", "--text", "Never mock the database.")
        code, out = self.run_cli("rules", "edit", "2", "--text", "use PNPM, not npm")
        self.assertEqual(code, 3)
        self.assertIn("DUPLICATE: rule 1", out)
        self.assertEqual(self.run_cli("rules", "edit", "1", "--text", "x" * 201)[0], 1)
        self.assertEqual(self.run_cli("rules", "edit", "3", "--text", "x")[0], 1)
        self.assertEqual(self.run_cli("rules", "edit", "1", "--text", "use pnpm, NOT npm.")[0], 0)  # its own words, reworded

    def test_rules_stay_short(self):
        code, out = self.run_cli("rules", "add", "--text", "x" * 201)
        self.assertEqual(code, 1)
        self.assertIn("TOO-LONG", out)
        for n in range(td.MAX_RULES):
            self.assertEqual(self.run_cli("rules", "add", "--text", f"rule number {n}")[0], 0)
        code, out = self.run_cli("rules", "add", "--text", "one more")
        self.assertEqual(code, 1)
        self.assertIn("FULL", out)

    def test_drop_rejects_bad_numbers(self):
        self.run_cli("rules", "add", "--text", "a rule")
        code, out = self.run_cli("rules", "drop", "2")
        self.assertEqual(code, 1)
        self.assertIn("NO-SUCH-RULE", out)
        self.assertIn("a rule", self.run_cli("rules", "show")[1])

    def test_lines_jorge_wrote_by_hand_are_ignored_not_lost_as_rules(self):
        (self.root / "rules.md").write_text("# TEMPO rules\nsome prose\n- kept rule\n")
        self.assertEqual(self.run_cli("rules", "show")[1].strip(), "1. kept rule")


class Cli(unittest.TestCase):
    def test_runs_as_a_script(self):
        script = Path(td.__file__)
        r = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("Eligibility", r.stdout)


if __name__ == "__main__":
    unittest.main()
