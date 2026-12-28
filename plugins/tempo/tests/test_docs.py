"""Tests for tempo_docs.py: status (drift between docs and code), ADR numbering and index, stamp, links.

Run: python3 -m unittest discover -s <plugin>/tests -p test_docs.py -v
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "docs" / "scripts" / "tempo_docs.py"
TEMPLATES = SCRIPT.parents[1] / "templates"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPT.parent))
import _inproc  # noqa: E402
import tempo_docs  # noqa: E402


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)

    def git(self, *a, env=None):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, **(env or {})}).stdout

    def write(self, path, text):
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def write_bytes(self, path, data):
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def commit(self, msg, *paths, date=None):
        self.git("add", "-A", *paths) if paths else self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg,
                 env={"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date} if date else None)
        return self.git("rev-parse", "HEAD").strip()

    def read(self, path):
        return (self.repo / path).read_text(encoding="utf-8")

    def run_docs(self, *args, code=0, env=None):
        e = {**os.environ, **(env or {})}
        r = _inproc.run_main(tempo_docs.main, [*args, "--repo", str(self.repo)], env=e)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def lines(self, *args):
        return self.run_docs(*args).splitlines()


class Status(Repo):
    def test_no_home(self):
        self.commit("base")
        out = self.lines("status")
        self.assertEqual(out[0], f"HOME: {(self.repo / 'docs').resolve()} MISSING")
        self.assertEqual(out[1], f"INDEX: {(self.repo / 'docs' / 'index.md').resolve()} MISSING")
        self.assertEqual(out[2], "STAMP: NONE")
        self.assertEqual(out[3], f"ADR: {(self.repo / 'docs' / 'adr').resolve()} MISSING NEXT 0001")
        self.assertEqual(out[-1], "DOCS: MISSING")

    def test_home_unmarked_then_marked_ok(self):
        self.write("src/app.py", "x\n")
        self.write("docs/index.md", "# Docs\n- [Architecture](architecture.md)\n")
        self.write("docs/architecture.md", "Entry: `src/app.py`\n")
        self.commit("docs")
        out = self.lines("status")
        self.assertIn("EXISTS", out[0])
        self.assertTrue(out[1].endswith(" UNMARKED"))
        self.assertEqual(out[-1], "DOCS: OK")
        stamped = self.lines("stamp")[0]
        self.assertRegex(stamped, r"^STAMP: [0-9a-f]{12} \d{4}-\d{2}-\d{2}$")
        out = self.lines("status")
        self.assertTrue(out[1].endswith(" MARKED"))
        self.assertEqual(out[2], stamped)

    def test_stale_after_code_commits(self):
        self.write("src/api/routes.py", "a\n")
        self.write("src/db.py", "a\n")
        self.write("docs/architecture.md", "Routes in `src/api/` and `src/db.py:12`; see [db](../src/db.py).\n")
        self.commit("docs and code")
        self.write("src/api/routes.py", "b\n")
        self.commit("change routes")
        self.write("src/db.py", "b\n")
        self.write("src/api/routes.py", "c\n")
        self.commit("change both")
        self.write("README.md", "unrelated\n")
        self.commit("unrelated")
        out = self.lines("status")
        self.assertIn("STALE docs/architecture.md <- src/api, src/db.py (2 commits)", out)
        self.assertEqual(out[-1], "DOCS: STALE 1")

    def test_doc_committed_with_code_is_current(self):
        self.write("src/a.py", "a\n")
        self.write("docs/a.md", "`src/a.py`\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.write("docs/a.md", "`src/a.py` changed\n")
        self.commit("code and doc together")
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_new_doc_is_not_judged_stale(self):
        self.write("src/a.py", "a\n")
        self.commit("code")
        self.write("docs/a.md", "`src/a.py`\n")
        out = self.lines("status")
        self.assertIn("NEW docs/a.md", out)
        self.assertEqual(out[-1], "DOCS: OK")

    def test_gone(self):
        self.write("src/old.py", "a\n")
        self.write("docs/a.md", "Uses `src/old.py` and `src/never.py` and `npm test`.\n")
        self.commit("one")
        (self.repo / "src/old.py").unlink()
        self.commit("remove old")
        out = self.lines("status")
        self.assertIn("GONE docs/a.md <- src/old.py", out)
        self.assertFalse(any("never.py" in l for l in out))
        self.assertEqual(out[-1], "DOCS: STALE 1")

    def test_citations_inside_docs_and_fences_are_ignored(self):
        self.write("src/a.py", "a\n")
        self.write("docs/index.md", "- [A](a.md) `docs/a.md`\n```\n`src/a.py`\n```\n")
        self.write("docs/a.md", "text\n")
        self.commit("one")
        self.write("docs/a.md", "text 2\n")
        self.write("src/a.py", "b\n")
        self.commit("two")
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_docs_file_adds_docs_outside_home(self):
        self.write("src/a.py", "a\n")
        self.write("README.md", "Run `src/a.py`.\n")
        self.write("docs/index.md", "# Docs\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.commit("two")
        listing = self.write("docs.txt", f"{self.repo / 'README.md'}\n\n{self.tmp / 'outside.md'}\n")
        out = self.lines("status", "--docs-file", str(listing))
        self.assertIn("STALE README.md <- src/a.py (1 commits)", out)
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_uncovered_needs_stamp(self):
        self.write("src/api/a.py", "a\n")
        self.write("src/web/b.py", "a\n")
        self.write("docs/index.md", "API in `src/api/a.py`\n")
        self.commit("one")
        self.run_docs("stamp")
        self.commit("stamp")
        self.assertFalse([l for l in self.lines("status") if l.startswith("UNCOVERED")])
        self.write("src/api/a.py", "b\n")
        self.write("src/web/b.py", "b\n")
        self.write("lib/tool/c/d.py", "b\n")
        self.write("node_modules/x/y.js", "b\n")
        self.write("docs/extra.md", "b\n")
        self.write("top.txt", "b\n")
        self.commit("two")
        unc = [l for l in self.lines("status") if l.startswith("UNCOVERED")]
        self.assertEqual(unc, ["UNCOVERED lib/tool", "UNCOVERED src/web"])

    def test_uncovered_without_stamp_is_silent(self):
        self.write("src/web/b.py", "a\n")
        self.write("docs/index.md", "# Docs\n")
        self.commit("one")
        self.write("src/web/b.py", "b\n")
        self.commit("two")
        self.assertFalse([l for l in self.lines("status") if l.startswith("UNCOVERED")])

    def test_uncovered_cap(self):
        self.write("docs/index.md", "# Docs\n")
        self.commit("one")
        self.run_docs("stamp")
        self.commit("stamp")
        for i in range(23):
            self.write(f"pkg/m{i:02d}/a.py", "x\n")
        self.commit("many")
        unc = [l for l in self.lines("status") if l.startswith("UNCOVERED")]
        self.assertEqual(len(unc), 21)
        self.assertEqual(unc[-1], "UNCOVERED ... 3 more")

    def test_adr_dup_and_broken_count(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Accepted\n")
        self.write("docs/adr/0002-c.md", "# ADR-0002: C\nStatus: Accepted\n")
        self.write("docs/index.md", "# Docs\n\n- [Gone](missing.md)\n- [Web](https://x.y/z)\n- [Anchor](#top)\n")
        self.commit("one")
        out = self.lines("status")
        self.assertIn(f"ADR: {(self.repo / 'docs/adr').resolve()} 3 NEXT 0003", out)
        self.assertIn("ADR-DUP 0002 docs/adr/0002-b.md docs/adr/0002-c.md", out)
        self.assertIn("BROKEN docs/index.md:3 missing.md", out)
        self.assertEqual(out[-1], "DOCS: STALE 2")

    def test_json(self):
        self.write("src/a.py", "a\n")
        self.write("docs/a.md", "`src/a.py` [x](nope.md)\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.commit("two")
        data = json.loads(self.run_docs("status", "--format", "json"))
        self.assertEqual(data["verdict"], "STALE")
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["stale"], [{"doc": "docs/a.md", "paths": ["src/a.py"], "commits": 1}])
        self.assertEqual(data["broken"], [{"doc": "docs/a.md", "line": 1, "target": "nope.md"}])
        self.assertEqual(data["index"]["state"], "MISSING")
        self.assertIsNone(data["stamp"])
        self.assertEqual(data["adr"]["next"], "0001")

    def test_custom_home_and_adr(self):
        self.write("docs/project/index.md", "# P\n")
        self.write("decisions/001-x.md", "# ADR-001: X\nStatus: Accepted\n")
        self.commit("one")
        out = self.lines("status", "--home", "docs/project", "--adr", "decisions")
        self.assertIn("EXISTS", out[0])
        self.assertEqual(out[3], f"ADR: {(self.repo / 'decisions').resolve()} 1 NEXT 002")

    def test_repo_without_commits(self):
        self.write("docs/index.md", "`src/a.py`\n")
        out = self.lines("status")
        self.assertIn("NEW docs/index.md", out)
        self.assertEqual(out[-1], "DOCS: OK")

    def test_adr_is_never_judged_but_its_citations_cover(self):
        self.write("src/a.py", "a\n")
        self.write("src/gone.py", "a\n")
        self.write("lib/b/c.py", "a\n")
        self.write("docs/index.md", "# Docs\n")
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Accepted\n"
                                         "See `src/a.py`, `src/gone.py`, `lib/b/c.py`.\n")
        self.commit("one")
        self.run_docs("stamp")
        self.commit("stamp")
        self.write("src/a.py", "b\n")
        (self.repo / "src/gone.py").unlink()
        self.write("lib/b/d.py", "b\n")
        self.commit("change and remove")
        out = self.lines("status")
        self.assertFalse([l for l in out if l.startswith(("STALE", "GONE", "UNCOVERED"))], out)
        self.assertEqual(out[-1], "DOCS: OK")

    def test_non_ascii_paths(self):
        self.write("src/café/x.py", "a\n")
        self.write("src/naïve/y.py", "a\n")
        self.write("docs/index.md", "See `src/café/x.py`.\n")
        self.commit("one")
        self.run_docs("stamp")
        self.commit("stamp")
        self.write("src/café/x.py", "b\n")
        self.write("src/naïve/y.py", "b\n")
        self.commit("two")
        out = self.lines("status")
        self.assertIn("STALE docs/index.md <- src/café/x.py (1 commits)", out)
        self.assertEqual([l for l in out if l.startswith("UNCOVERED")], ["UNCOVERED src/naïve"])

    def test_gitignored_and_skipped_folders_are_not_docs(self):
        self.write(".gitignore", "docs/ignored/\n")
        self.write("docs/index.md", "# Docs\n")
        self.write("docs/node_modules/pkg/README.md", "[c](./CHANGELOG.md)\n")
        self.write("docs/ignored/x.md", "[c](./nope.md)\n")
        self.write("docs/build/y.md", "[c](./nope.md)\n")
        self.write("docs/guide/z.md", "untracked, kept\n")
        out = self.lines("status")
        self.assertEqual([l for l in out if l.startswith("NEW")],
                         ["NEW docs/guide/z.md", "NEW docs/index.md"])
        self.assertEqual(out[-1], "DOCS: OK")

    def test_route_paths_with_brackets_and_parens(self):
        self.write("app/(auth)/login/page.tsx", "a\n")
        self.write("app/users/[id]/page.tsx", "a\n")
        self.write("src/routes/[slug]/+page.svelte", "a\n")
        self.write("docs/index.md", "`app/(auth)/login/page.tsx` `app/users/[id]/page.tsx` "
                                    "[r](../src/routes/[slug]/+page.svelte) [g](../app/(auth)/login/page.tsx)\n")
        self.commit("one")
        self.run_docs("stamp")
        self.commit("stamp")
        for f in ("app/(auth)/login/page.tsx", "app/users/[id]/page.tsx", "src/routes/[slug]/+page.svelte"):
            self.write(f, "b\n")
        self.commit("two")
        out = self.lines("status")
        self.assertIn("STALE docs/index.md <- app/(auth)/login/page.tsx, app/users/[id]/page.tsx, "
                      "src/routes/[slug]/+page.svelte (1 commits)", out)
        self.assertFalse([l for l in out if l.startswith(("UNCOVERED", "BROKEN"))], out)

    def test_unknown_stamp_falls_back_to_the_stamp_date(self):
        self.write("src/old/a.py", "a\n")
        self.write("docs/index.md", "# Docs\n\n<!-- tempo-docs: refreshed deadbeef1234 2020-01-01 -->\n")
        self.commit("one", date="2020-01-02T12:00:00")
        out = self.lines("status")
        self.assertIn("STAMP: deadbeef1234 2020-01-01 UNKNOWN, using ROOT", out)
        self.assertIn("UNCOVERED src/old", out)
        self.write("docs/index.md", "# Docs\n\n<!-- tempo-docs: refreshed deadbeef1234 2020-02-01 -->\n")
        base = self.commit("two", date="2020-01-31T12:00:00")
        self.write("src/new/b.py", "b\n")
        self.commit("three", date="2020-02-01T12:00:00")
        out = self.lines("status")
        self.assertIn(f"STAMP: deadbeef1234 2020-02-01 UNKNOWN, using {base[:12]}", out)
        self.assertEqual([l for l in out if l.startswith("UNCOVERED")], ["UNCOVERED src/new"])
        stamp = json.loads(self.run_docs("status", "--format", "json"))["stamp"]
        self.assertEqual((stamp["found"], stamp["base"]), (False, base[:12]))

    def test_gone_needs_the_path_at_the_docs_commit(self):
        self.write(".env", "x\n")
        self.write("src/a.py", "a\n")
        self.commit("one")
        self.git("rm", "-q", ".env")
        self.write(".gitignore", ".env\n")
        self.commit("drop env")
        self.write("docs/index.md", "Copy `.env.example` to `.env`; see `src/a.py`.\n")
        self.commit("doc")
        self.git("rm", "-q", "--cached", "src/a.py")
        self.write(".gitignore", ".env\nsrc/a.py\n")
        self.commit("untrack a.py, copy stays")
        out = self.lines("status")
        self.assertEqual([l for l in out if l.startswith("GONE")], ["GONE docs/index.md <- src/a.py"])

    def test_link_targets_decoded_and_angled(self):
        self.write("src/my dir/y.py", "a\n")
        self.write("docs/index.md", "[y](../src/my%20dir/y.py) [z](<../src/my dir/y.py>) [n](<no such.md>)\n")
        self.commit("one")
        self.write("src/my dir/y.py", "b\n")
        self.commit("two")
        out = self.lines("status")
        self.assertIn("STALE docs/index.md <- src/my dir/y.py (1 commits)", out)
        self.assertEqual([l for l in out if l.startswith("BROKEN")], ["BROKEN docs/index.md:1 no such.md"])

    def test_backslash_paths_and_line_column_suffix(self):
        self.write("src/api/f.py", "a\n")
        self.write("src/b/f.py", "a\n")
        self.write("docs/index.md", "`src\\api\\f.py` and `src/b/f.py:12:5`\n")
        self.commit("one")
        self.write("src/api/f.py", "b\n")
        self.write("src/b/f.py", "b\n")
        self.commit("two")
        self.assertIn("STALE docs/index.md <- src/api/f.py, src/b/f.py (1 commits)", self.lines("status"))

    def test_home_inside_repo_absolute_or_outside(self):
        self.write("docs/project/index.md", "# P\n")
        self.commit("one")
        out = self.lines("status", "--home", str(self.repo / "docs/project"))
        self.assertIn("EXISTS", out[0])
        for flag, val in (("--home", str(self.tmp)), ("--adr", "../decisions"), ("--home", "/")):
            r = subprocess.run([sys.executable, str(SCRIPT), "adr", "next", "--title", "X", flag, val,
                                "--repo", str(self.repo)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 2, (flag, val))
            self.assertIn("outside the repo", r.stderr)

    def test_doc_edit_acknowledges_only_its_own_paths(self):
        self.write("src/db.ts", "a\n")
        self.write("src/api.ts", "a\n")
        self.write("docs/index.md", "# Docs\n")
        self.write("docs/architecture.md", "DB in `src/db.ts`.\nAPI in `src/api.ts`.\n")
        self.commit("one")
        self.run_docs("stamp")
        self.commit("stamp")
        self.write("src/db.ts", "b\n")
        self.commit("db schema change")
        self.write("src/api.ts", "b\n")
        self.write("docs/architecture.md", "DB in `src/db.ts`.\nAPI in `src/api.ts`, v2.\n")
        self.commit("api change with its doc")
        out = self.lines("status")
        self.assertIn("STALE docs/architecture.md <- src/db.ts (1 commits)", out)
        self.run_docs("stamp")
        self.commit("update: no doc edits needed, stamp")
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_stamp_off_history_is_unknown(self):
        self.write("src/a.py", "a\n")
        self.write("docs/a.md", "`src/a.py`\n")
        self.commit("one", date="2026-01-01T12:00:00")
        self.git("checkout", "-q", "-b", "side")
        side = self.commit("side", date="2026-01-02T12:00:00")
        self.git("checkout", "-q", "main")
        self.write("src/a.py", "b\n")
        two = self.commit("two", date="2026-01-03T12:00:00")
        self.write("docs/index.md", f"# Docs\n\n<!-- tempo-docs: refreshed {side[:12]} 2026-01-04 -->\n")
        self.commit("stamp from a squash-merged branch", date="2026-01-05T12:00:00")
        out = self.lines("status")
        self.assertIn(f"STAMP: {side[:12]} 2026-01-04 UNKNOWN, using {two[:12]}", out)
        self.assertFalse([l for l in out if l.startswith("STALE")], out)
        stamp = json.loads(self.run_docs("status", "--format", "json"))["stamp"]
        self.assertEqual((stamp["found"], stamp["base"]), (False, two[:12]))

    def test_gone_survives_a_later_doc_edit(self):
        self.write("src/old.py", "a\n")
        self.write("src/keep.py", "a\n")
        self.write("docs/a.md", "`src/old.py` and `src/keep.py`\n")
        self.commit("one")
        self.git("rm", "-q", "src/old.py")
        self.write("docs/a.md", "`src/old.py` and `src/keep.py`, typo\n")
        self.commit("drop old, edit doc")
        self.write("docs/a.md", "`src/old.py` and `src/keep.py`, typo fixed\n")
        self.commit("typo")
        self.assertEqual([l for l in self.lines("status") if l.startswith("GONE")], ["GONE docs/a.md <- src/old.py"])

    def test_rename_does_not_acknowledge_code_changes(self):
        self.write("src/a.py", "a\n")
        self.write("notes/a.md", "`src/a.py`\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.commit("code")
        self.lines("move", "--from", "notes/a.md", "--to", "docs/a.md")
        self.commit("move the doc")
        self.assertIn("STALE docs/a.md <- src/a.py (1 commits)", self.lines("status"))
        self.write("docs/index.md", "# Docs\n")
        self.commit("index")
        self.lines("stamp")
        self.commit("reviewed: stamp")
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_adr_subfolders_are_never_judged(self):
        self.write("src/a.py", "a\n")
        self.write("src/b.py", "a\n")
        self.write("docs/adr/superseded/0001-x.md", "# ADR-0001: X\n`src/a.py` `src/b.py`\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.git("rm", "-q", "src/b.py")
        self.commit("two")
        out = self.lines("status")
        self.assertFalse([l for l in out if l.startswith(("STALE", "GONE", "NEW"))], out)

    def test_repo_is_a_subfolder(self):
        self.write("app/src/a.py", "a\n")
        self.write("app/docs/a.md", "`src/a.py`\n")
        self.write("app/docs/index.md", "# Docs\n")
        self.commit("one")
        self.repo = self.repo / "app"
        self.run_docs("stamp")
        self.commit("stamp")
        self.write("src/a.py", "b\n")
        self.write("lib/x/y.py", "b\n")
        self.commit("two")
        out = self.lines("status")
        self.assertIn("STALE docs/a.md <- src/a.py (1 commits)", out)
        self.assertEqual([l for l in out if l.startswith("UNCOVERED")], ["UNCOVERED lib/x"])

    def test_building_index(self):
        self.write("docs/index.md", "# Docs\n\n<!-- tempo-docs: building -->\n")
        self.commit("one")
        out = self.lines("status")
        self.assertTrue(out[1].endswith(" BUILDING"), out)
        self.assertEqual(json.loads(self.run_docs("status", "--format", "json"))["index"]["state"], "BUILDING")

    def test_uncovered_ignores_deleted_folders(self):
        self.write("legacy/a.py", "a\n")
        self.write("docs/index.md", "# Docs\n")
        self.commit("one")
        self.run_docs("stamp")
        self.commit("stamp")
        self.git("rm", "-q", "-r", "legacy")
        self.write("lib/x/a.py", "a\n")
        self.commit("drop legacy")
        self.assertEqual([l for l in self.lines("status") if l.startswith("UNCOVERED")], ["UNCOVERED lib/x"])

    def test_fences_comments_and_indented_code_are_not_read(self):
        self.write("legacy/old.ts", "a\n")
        self.write("docs/index.md", "# Docs\n\n````markdown\n```bash\nrm `legacy/old.ts`\n```\n[in](fence.md)\n````\n"
                                    "<!-- [old](removed.md) -->\n<!--\n[multi](gone.md)\n-->\n\n"
                                    "    [code](indented.md)\n\n- item\n\n    [listed](nope.md)\n\n"
                                    "~~~\n```\n[tilde](t.md)\n~~~\n[after](after.md)\n")
        self.commit("one")
        self.git("rm", "-q", "-r", "legacy")
        self.commit("drop legacy")
        out = self.lines("status")
        self.assertFalse([l for l in out if l.startswith("GONE")], out)
        self.assertEqual([l for l in out if l.startswith("BROKEN")],
                         ["BROKEN docs/index.md:18 nope.md", "BROKEN docs/index.md:24 after.md"])

    def test_fence_indented_in_a_list(self):
        self.write("docs/index.md", "1. Step one:\n\n    ```bash\n    echo \"[not a link](missing.md)\"\n    ```\n"
                                    "2. [after](after.md)\n")
        self.assertEqual(self.lines("links"), ["BROKEN docs/index.md:6 after.md", "LINKS: BROKEN 1"])

    def test_reference_definitions(self):
        self.write("src/a.py", "a\n")
        self.write("docs/index.md", "See [ref] and [a].\n\n[ref]: ../src/missing.ts\n[a]: <../src/a.py> \"t\"\n"
                                    "[^1]: a footnote, not a link\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.commit("two")
        out = self.lines("status")
        self.assertIn("STALE docs/index.md <- src/a.py (1 commits)", out)
        self.assertEqual([l for l in out if l.startswith("BROKEN")], ["BROKEN docs/index.md:3 ../src/missing.ts"])

    def test_shallow_clone(self):
        self.write("src/a.py", "a\n")
        self.write("docs/a.md", "`src/a.py`\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.commit("two")
        shallow = self.tmp / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{self.repo}", str(shallow)], check=True)
        self.repo = shallow
        out = self.lines("status")
        self.assertEqual(out[3], "SHALLOW")
        self.assertIn("NEW docs/a.md", out)
        self.assertTrue(json.loads(self.run_docs("status", "--format", "json"))["shallow"])

    def test_utf8_output_on_a_cp1252_console(self):
        self.write("docs/adr/0001-x.md", "# ADR-0001: Use 日本 → x\nStatus: Accepted\n")
        out = self.run_docs("adr", "list", env={"PYTHONIOENCODING": "cp1252"})
        self.assertIn("Use 日本 → x", out)

    def test_area_adr_folders(self):
        self.write("src/a.py", "a\n")
        self.write("docs/index.md", "# Docs\n")
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.write("services/api/adr/0001-b.md", "# ADR-0001: B\nStatus: Accepted\n`src/a.py`\n")
        self.write("services/api/adr/0002-c.md", "# ADR-0002: C\n")
        self.write("services/api/adr/0002-d.md", "# ADR-0002: D\n")
        self.write("services/api/adr/README.md", "`src/a.py`\n")
        self.commit("one")
        self.write("src/a.py", "b\n")
        self.commit("two")
        out = self.lines("status", "--adr", "docs/adr", "--adr", "services/api/adr")
        self.assertEqual([l for l in out if l.startswith("ADR")], [
            f"ADR: {(self.repo / 'docs/adr').resolve()} 1 NEXT 0002",
            f"ADR: {(self.repo / 'services/api/adr').resolve()} 3 NEXT 0003",
            "ADR-DUP 0002 services/api/adr/0002-c.md services/api/adr/0002-d.md"])
        self.assertFalse([l for l in out if l.startswith(("STALE", "NEW"))], out)
        data = json.loads(self.run_docs("status", "--format", "json", "--adr", "docs/adr",
                                        "--adr", "services/api/adr"))
        self.assertEqual(data["adr"]["path"], str((self.repo / "docs/adr").resolve()))
        self.assertEqual(len(data["adrs"]), 2)
        self.run_docs("adr", "next", "--title", "X", "--adr", "docs/adr", "--adr", "services/api/adr", code=2)


class Adr(Repo):
    def test_next_default_width_and_consecutive(self):
        out = self.lines("adr", "next", "--title", "Use Postgres", "--title", "Café & REST: v2!")
        self.assertEqual(out, ["ADR: docs/adr/0001-use-postgres.md NUMBER 0001",
                               "ADR: docs/adr/0002-cafe-rest-v2.md NUMBER 0002"])
        self.assertFalse((self.repo / "docs").exists())

    def test_next_with_absolute_adr_inside_repo_is_relative(self):
        out = self.lines("adr", "next", "--title", "X", "--adr", str(self.repo / "decisions"))
        self.assertEqual(out, ["ADR: decisions/0001-x.md NUMBER 0001"])

    def test_date_named_folder(self):
        self.write("docs/adr/2023-04-12-use-postgres.md", "# Use Postgres\nStatus: Accepted\n")
        self.write("docs/adr/2023-09-01-use-redis.md", "# Use Redis\nStatus: Accepted\n")
        self.write("docs/index.md", "# Docs\n")
        self.commit("one")
        today = datetime.date.today().isoformat()
        self.assertEqual(self.lines("adr", "next", "--title", "Use Kafka"),
                         [f"ADR: docs/adr/{today}-use-kafka.md NUMBER {today}"])
        out = self.lines("status")
        self.assertFalse([l for l in out if l.startswith("ADR-DUP")])
        self.assertTrue(out[3].endswith(f" 2 NEXT {today}"))
        self.assertEqual(out[-1], "DOCS: OK")
        self.assertEqual(self.lines("adr", "list")[0],
                         "2023-04-12 Accepted Use Postgres docs/adr/2023-04-12-use-postgres.md")

    def test_next_follows_existing_width(self):
        self.write("docs/adr/001-a.md", "# A\n")
        self.write("docs/adr/007-b.md", "# B\n")
        self.write("docs/adr/index.md", "x\n")
        out = self.lines("adr", "next", "--title", "C", "--title", "D")
        self.assertEqual([l.split()[-1] for l in out], ["008", "009"])
        self.assertTrue(out[0].endswith("/008-c.md NUMBER 008"))

    def test_list_in_number_order_with_status_and_title(self):
        self.write("docs/adr/0010-late.md", "# ADR-0010: Late\nStatus: Accepted · Date: 2026-01-01 · Source: x\n")
        self.write("docs/adr/0002-old.md",
                   "# ADR-0002: Old one\nStatus: Superseded by ADR-0010 · Date: 2025-01-01\n")
        self.write("docs/adr/0003-madr.md", "# Use MADR\n\n## Status\n\nDeprecated\n")
        self.write("docs/adr/0004-bold.md", "# ADR 4: Bold\n**Status:** Accepted\n")
        self.write("docs/adr/0005-none.md", "no heading\n")
        self.assertEqual(self.lines("adr", "list"), [
            "0002 Superseded by ADR-0010 Old one docs/adr/0002-old.md",
            "0003 Deprecated Use MADR docs/adr/0003-madr.md",
            "0004 Accepted Bold docs/adr/0004-bold.md",
            "0005 UNKNOWN 0005-none docs/adr/0005-none.md",
            "0010 Accepted Late docs/adr/0010-late.md",
            "ADR-LIST: 5"])

    def test_names_without_a_title(self):
        self.write("docs/adr/ADR-001.md", "# ADR-001: A\n")
        self.write("docs/adr/ADR-002.md", "# ADR-002: B\n")
        self.assertEqual(self.lines("adr", "list")[-1], "ADR-LIST: 2")
        self.assertEqual(self.lines("adr", "next", "--title", "New"), ["ADR: docs/adr/ADR-003-new.md NUMBER 003"])
        self.write("old/0007.md", "# ADR-0007: Q\n")
        self.commit("one")
        out = self.lines("adr", "merge", "--from", "old")
        self.assertEqual(out[0], "MERGED old/0007.md -> docs/adr/ADR-003.md ADR-0007 -> ADR-003")

    def test_year_named_notes_are_not_adrs(self):
        self.write("docs/adr/001-a.md", "# A\n")
        self.write("docs/adr/002-b.md", "# B\n")
        self.write("docs/adr/2023-notes.md", "# Notes\n")
        self.assertEqual(self.lines("adr", "list")[-1], "ADR-LIST: 2")
        self.assertEqual(self.lines("adr", "next", "--title", "C"), ["ADR: docs/adr/003-c.md NUMBER 003"])
        self.write("solo/2024-q1-review.md", "# Q1\n")
        self.assertEqual(self.lines("adr", "list", "--adr", "solo"), ["ADR-LIST: 0"])
        self.write("dec/0001-a.md", "# A\n")
        self.write("dec/0002-b.md", "# B\n")
        self.write("dec/2023-notes.md", "# Notes\n")
        self.assertEqual(self.lines("adr", "list", "--adr", "dec")[-1], "ADR-LIST: 2")
        self.assertEqual(self.lines("adr", "next", "--adr", "dec", "--title", "C"),
                         ["ADR: dec/0003-c.md NUMBER 0003"])

    def test_index_links_odd_names(self):
        self.write("docs/adr/0011-has space (x).md", "# ADR-0011: T\nStatus: Accepted\n")
        self.lines("adr", "index")
        self.assertIn("| [0011](0011-has%20space%20%28x%29.md) | T | Accepted |", self.read("docs/adr/index.md"))
        self.assertEqual(self.lines("links", "--adr", "docs/adr"), ["LINKS: OK"])

    def test_index_check_readme_is_foreign(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\n")
        self.write("docs/adr/README.md", "# ADRs\n- [1](0001-a.md)\n")
        self.assertEqual(self.lines("adr", "index", "--check"),
                         [f"ADR-INDEX: {(self.repo / 'docs/adr/README.md').resolve()} 1 FOREIGN"])

    def test_list_empty(self):
        self.assertEqual(self.lines("adr", "list"), ["ADR-LIST: 0"])

    def test_index_creates_and_is_idempotent(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A | pipe\nStatus: Accepted\n")
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Superseded by ADR-0003\n")
        out = self.lines("adr", "index")
        idx = (self.repo / "docs/adr/index.md").resolve()
        self.assertEqual(out, [f"ADR-INDEX: {idx} 2"])
        first = idx.read_text(encoding="utf-8")
        self.assertIn("| [0001](0001-a.md) | A \\| pipe | Accepted |", first)
        self.assertIn("| [0002](0002-b.md) | B | Superseded by ADR-0003 |", first)
        self.lines("adr", "index")
        self.assertEqual(idx.read_text(encoding="utf-8"), first)
        self.assertEqual(first.count("<!-- tempo-docs:adr-index -->"), 1)

    def test_index_keeps_text_around_markers_and_adds_new_rows(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.write("docs/adr/index.md", "# Decisions\n\nIntro.\n\n<!-- tempo-docs:adr-index -->\nold\n"
                                        "<!-- /tempo-docs:adr-index -->\n\nFooter.\n")
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Accepted\n")
        self.lines("adr", "index")
        text = (self.repo / "docs/adr/index.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Decisions\n\nIntro.\n\n<!-- tempo-docs:adr-index -->\n| ADR |"))
        self.assertTrue(text.endswith("<!-- /tempo-docs:adr-index -->\n\nFooter.\n"))
        self.assertNotIn("old", text)
        self.assertIn("[0002](0002-b.md)", text)

    def test_index_appends_markers_to_a_foreign_index(self):
        self.write("docs/adr/index.md", "# Our ADRs\n")
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.assertTrue(self.lines("adr", "index")[0].endswith(" 1 FOREIGN"))
        self.assertEqual((self.repo / "docs/adr/index.md").read_text(encoding="utf-8"), "# Our ADRs\n")
        self.lines("adr", "index", "--adopt")
        text = (self.repo / "docs/adr/index.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Our ADRs\n\n<!-- tempo-docs:adr-index -->"))

    def test_index_check_writes_nothing(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        idx = (self.repo / "docs/adr/index.md").resolve()
        self.assertEqual(self.lines("adr", "index", "--check"), [f"ADR-INDEX: {idx} 1 OUTDATED"])
        self.assertFalse(idx.exists())
        self.lines("adr", "index")
        self.assertEqual(self.lines("adr", "index", "--check"), [f"ADR-INDEX: {idx} 1 CURRENT"])
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Accepted\n")
        before = idx.read_text(encoding="utf-8")
        self.assertEqual(self.lines("adr", "index", "--check"), [f"ADR-INDEX: {idx} 2 OUTDATED"])
        self.assertEqual(idx.read_text(encoding="utf-8"), before)

    def test_index_check_foreign(self):
        self.write("docs/adr/index.md", "# Our ADRs\n\n| 1 | A |\n")
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.assertTrue(self.lines("adr", "index", "--check")[0].endswith(" 1 FOREIGN"))

    def test_index_keeps_crlf(self):
        self.write_bytes("docs/adr/index.md", b"# ADRs\r\n\r\n<!-- tempo-docs:adr-index -->\r\nold\r\n"
                                              b"<!-- /tempo-docs:adr-index -->\r\n")
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.lines("adr", "index")
        raw = (self.repo / "docs/adr/index.md").read_bytes()
        self.assertIn(b"| [0001](0001-a.md) | A | Accepted |\r\n", raw)
        self.assertNotRegex(raw, rb"[^\r]\n")
        self.assertTrue(self.lines("adr", "index", "--check")[0].endswith(" CURRENT"))

    def test_index_check_on_missing_folder_creates_nothing(self):
        out = self.lines("adr", "index", "--check", "--adr", "nowhere")
        self.assertTrue(out[0].endswith("nowhere/index.md 0 OUTDATED"))
        self.assertFalse((self.repo / "nowhere").exists())

    def test_index_on_empty_folder(self):
        out = self.lines("adr", "index", "--adr", "decisions")
        self.assertTrue(out[0].endswith("decisions/index.md 0"))
        self.assertTrue((self.repo / "decisions/index.md").exists())

    def test_prefixed_names_keep_prefix_and_width(self):
        self.write("docs/index.md", "# Docs\n")
        for i in (1, 2, 3):
            self.write(f"dec/ADR-00{i}-x{i}.md", f"# ADR-00{i}: X{i}\nStatus: Accepted\n`src/a.ts`\n")
        self.write("dec/0000-template.md", "# ADR-0000: template\n")
        self.write("dec/adr-template.md", "# template\n")
        self.write("dec/README.md", "`src/a.ts`\n")
        self.write("src/a.ts", "a\n")
        self.commit("one")
        self.write("src/a.ts", "b\n")
        self.commit("two")
        self.assertEqual(self.lines("adr", "next", "--adr", "dec", "--title", "New"),
                         ["ADR: dec/ADR-004-new.md NUMBER 004"])
        self.assertEqual(self.lines("adr", "list", "--adr", "dec")[-1], "ADR-LIST: 3")
        out = self.lines("status", "--adr", "dec")
        self.assertFalse([l for l in out if l.startswith("STALE")], out)
        self.write("low/adr_0007_y.md", "# y\n")
        self.assertEqual(self.lines("adr", "next", "--adr", "low", "--title", "Z"),
                         ["ADR: low/adr_0008_z.md NUMBER 0008"])


class Stamp(Repo):
    def test_insert_then_replace(self):
        self.write("docs/index.md", "# Docs\n\ntext\n\n\n")
        first = self.commit("one")
        out = self.lines("stamp")
        self.assertEqual(out[0].split()[1], first[:12])
        text = (self.repo / "docs/index.md").read_text(encoding="utf-8")
        self.assertRegex(text, r"^# Docs\n\ntext\n\n<!-- tempo-docs: refreshed [0-9a-f]{12} \d{4}-\d{2}-\d{2} -->\n$")
        second = self.commit("two")
        self.lines("stamp")
        text = (self.repo / "docs/index.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("tempo-docs: refreshed"), 1)
        self.assertIn(second[:12], text)
        self.assertTrue(text.rstrip("\n").endswith("-->"))

    def test_explicit_sha(self):
        self.write("docs/index.md", "# Docs\n<!-- tempo-docs: refreshed abcdefabcdef 2020-01-01 -->\nmore\n")
        first = self.commit("one")
        self.commit("two")
        out = self.lines("stamp", "--sha", first)
        self.assertTrue(out[0].startswith(f"STAMP: {first[:12]} "))
        text = (self.repo / "docs/index.md").read_text(encoding="utf-8")
        self.assertNotIn("abcdefabcdef", text)
        self.assertTrue(text.startswith("# Docs\nmore\n\n<!-- tempo-docs"))

    def test_keeps_crlf(self):
        self.write_bytes("docs/index.md", b"# Docs\r\n\r\ntext\r\n")
        self.commit("one")
        self.lines("stamp")
        raw = (self.repo / "docs/index.md").read_bytes()
        self.assertRegex(raw, rb"^# Docs\r\n\r\ntext\r\n\r\n<!-- tempo-docs: refreshed [0-9a-f]{12} [0-9-]{10} -->\r\n$")

    def test_missing_index_fails(self):
        self.commit("one")
        r = subprocess.run([sys.executable, str(SCRIPT), "stamp", "--repo", str(self.repo)],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 2)
        self.assertIn("ERROR:", r.stderr)

    def test_bad_sha_fails(self):
        self.write("docs/index.md", "# Docs\n")
        self.commit("one")
        self.run_docs("stamp", "--sha", "nope", code=2)

    def test_replaces_the_building_line(self):
        self.write("docs/index.md", "# Docs\n\n<!-- tempo-docs: building -->\n")
        self.commit("one")
        self.lines("stamp")
        text = self.read("docs/index.md")
        self.assertNotIn("building", text)
        self.assertTrue(self.lines("status")[1].endswith(" MARKED"))


class Links(Repo):
    def test_links(self):
        self.write("src/a.py", "x\n")
        self.write("docs/index.md", "# D\n[ok](a.md) [ok2](../src/a.py#L3) [root](/src/a.py)\n"
                                    "`[not](a-link.md)`\n```\n[fenced](nope.md)\n```\n"
                                    "[bad](sub/missing.md \"t\") ![img](img/x.png) [mail](mailto:a@b)\n")
        self.write("docs/a.md", "[up](index.md)\n")
        out = self.lines("links")
        self.assertEqual(out, ["BROKEN docs/index.md:7 sub/missing.md", "BROKEN docs/index.md:7 img/x.png",
                               "LINKS: BROKEN 2"])
        (self.repo / "docs/index.md").write_text("# D\n[ok](a.md)\n", encoding="utf-8")
        self.assertEqual(self.lines("links"), ["LINKS: OK"])

    def test_usage_error_exits_2(self):
        r = subprocess.run([sys.executable, str(SCRIPT), "adr", "next"], capture_output=True, text=True,
                           encoding="utf-8")
        self.assertEqual(r.returncode, 2)

class Move(Repo):
    def setUp(self):
        super().setUp()
        self.write("README.md", "# R\n[guide](notes/guide.md)\n")
        self.write("docs/index.md", "# Docs\n- [Setup](../notes/guide.md#setup) ![pic](../notes/pic.png)\n"
                                    "- See [g] and `notes/guide.md:3`.\n\n[g]: ../notes/guide.md\n"
                                    "```\n[fenced](../notes/guide.md)\n```\n")
        self.write("notes/guide.md", "# Guide\n[readme](../README.md) [other](other.md) [web](https://x.y)\n")
        self.write("notes/other.md", "# Other\n")
        self.write_bytes("notes/pic.png", b"\x89PNG\0\0")
        self.write("src/app.py", "# docs: see notes/guide.md\nNOTES = 'mynotes/x'\n")
        self.commit("one")

    def test_move_folder(self):
        out = self.lines("move", "--from", "notes", "--to", "docs/notes")
        self.assertEqual(out[:3], ["MOVED notes/guide.md -> docs/notes/guide.md",
                                   "MOVED notes/other.md -> docs/notes/other.md",
                                   "MOVED notes/pic.png -> docs/notes/pic.png"])
        self.assertEqual(sorted(l for l in out if l.startswith("RELINKED")), [
            "RELINKED README.md:2", "RELINKED docs/index.md:2", "RELINKED docs/index.md:2",
            "RELINKED docs/index.md:3", "RELINKED docs/index.md:5", "RELINKED docs/notes/guide.md:2"])
        self.assertEqual([l for l in out if l.startswith("REF")], ["REF src/app.py:1 notes"])
        self.assertEqual(out[-1], "MOVE: OK 3 6 REFS 1")
        self.assertEqual(self.read("docs/index.md"),
                         "# Docs\n- [Setup](notes/guide.md#setup) ![pic](notes/pic.png)\n"
                         "- See [g] and `docs/notes/guide.md:3`.\n\n[g]: notes/guide.md\n"
                         "```\n[fenced](../notes/guide.md)\n```\n")
        self.assertEqual(self.read("docs/notes/guide.md"),
                         "# Guide\n[readme](../../README.md) [other](other.md) [web](https://x.y)\n")
        self.assertEqual(self.read("README.md"), "# R\n[guide](docs/notes/guide.md)\n")
        self.assertFalse((self.repo / "notes").exists())
        self.assertIn("R  notes/other.md -> docs/notes/other.md", self.git("status", "--porcelain"))

    def tracked_tempo_docs_repo(self):
        """docs/ tracked, .gitignore re-including .tempo/docs, info/exclude holding .tempo/."""
        self.write(".gitignore", "!.tempo/\n.tempo/*\n!.tempo/config.yaml\n!.tempo/docs/\n")
        self.commit("ignore rules")
        (self.repo / ".git" / "info").mkdir(parents=True, exist_ok=True)
        (self.repo / ".git" / "info" / "exclude").write_text(".tempo/\n")
        self.write("docs/index.md", "# Docs\n- [Arch](arch.md) [code](../src/a.py)\n")
        self.write("docs/arch.md", "# Arch\n[home](index.md) and `src/a.py`.\n")
        self.write("README.md", "# R\n[docs](docs/index.md)\n")
        self.write("src/a.py", "# see docs/arch.md\n")
        self.commit("tracked docs")

    def test_move_into_a_tracked_tempo_docs(self):
        self.tracked_tempo_docs_repo()
        out = self.lines("move", "--from", "docs", "--to", ".tempo/docs")
        self.assertEqual(out[:2], ["MOVED docs/arch.md -> .tempo/docs/arch.md",
                                   "MOVED docs/index.md -> .tempo/docs/index.md"])
        self.assertEqual([l for l in out if l.startswith("REF")], ["REF src/a.py:1 docs"])
        self.assertEqual(sorted(l for l in out if l.startswith("RELINKED")),
                         ["RELINKED .tempo/docs/index.md:2", "RELINKED README.md:2"])
        self.assertEqual(out[-1], "MOVE: OK 2 2 REFS 1")
        self.assertEqual(self.read(".tempo/docs/index.md"), "# Docs\n- [Arch](arch.md) [code](../../src/a.py)\n")
        self.assertEqual(self.read("README.md"), "# R\n[docs](.tempo/docs/index.md)\n")
        self.assertEqual(self.read("src/a.py"), "# see docs/arch.md\n")  # a mention in code is never rewritten
        self.assertFalse((self.repo / "docs").exists())
        self.assertEqual(sorted(self.git("status", "--porcelain").splitlines()),
                         [" M README.md", "R  docs/arch.md -> .tempo/docs/arch.md",
                          "RM docs/index.md -> .tempo/docs/index.md"])  # renames staged, link edits not
        self.assertFalse([l for l in self.lines("status", "--home", ".tempo/docs") if l.startswith("ERROR")])
        self.assertFalse([l for l in self.lines("links", "--home", ".tempo/docs") if l.startswith("ERROR")])

    def test_move_into_a_tracked_tempo_docs_dry_run(self):
        self.tracked_tempo_docs_repo()
        dry = self.lines("move", "--from", "docs", "--to", ".tempo/docs", "--dry-run")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue((self.repo / "docs/index.md").exists())
        self.assertFalse((self.repo / ".tempo/docs").exists())
        self.assertEqual(dry[-1], "MOVE: OK 2 2 REFS 1")
        self.assertEqual(self.lines("move", "--from", "docs", "--to", ".tempo/docs"), dry)

    def test_move_file_keeps_crlf(self):
        self.write_bytes("CONTRIBUTING.md", b"# C\r\nSee [readme](README.md).\r\n")
        self.write("README.md", "# R\n[c](CONTRIBUTING.md#rules)\n")
        self.commit("two")
        out = self.lines("move", "--from", "CONTRIBUTING.md", "--to", "docs/contributing.md")
        self.assertEqual(out[-1], "MOVE: OK 1 2 REFS 0")
        self.assertEqual((self.repo / "docs/contributing.md").read_bytes(),
                         b"# C\r\nSee [readme](../README.md).\r\n")
        self.assertEqual(self.read("README.md"), "# R\n[c](docs/contributing.md#rules)\n")

    def test_dry_run_changes_nothing(self):
        before = self.git("status", "--porcelain")
        out = self.lines("move", "--from", "notes", "--to", "docs/notes", "--dry-run")
        self.assertEqual(out[-1], "MOVE: OK 3 6 REFS 1")
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertTrue((self.repo / "notes/guide.md").exists())

    def test_refusals(self):
        self.write("docs/notes/x.md", "x\n")
        self.run_docs("move", "--from", "notes", "--to", "docs/notes", code=2)
        self.write("notes/other.md", "# Other, edited\n")
        self.run_docs("move", "--from", "notes", "--to", "elsewhere", code=2)
        self.run_docs("move", "--from", "../x", "--to", "elsewhere", code=2)
        self.assertTrue((self.repo / "notes/guide.md").exists())

    def test_moves_in_a_row_ignore_their_own_edits(self):
        self.write("wiki/w.md", "[n](../notes/other.md)\n")
        self.write("decisions/0001-x.md", "# ADR-0001: X\n[w](../wiki/w.md)\n")
        self.commit("two")
        self.lines("move", "--from", "notes", "--to", "docs/notes")
        self.assertIn(" M wiki/w.md", self.git("status", "--porcelain"))
        self.lines("move", "--from", "wiki", "--to", "docs/wiki")
        self.lines("move", "--from", "docs/notes", "--to", "docs/guide")
        self.lines("adr", "merge", "--from", "decisions")
        self.assertEqual(self.read("docs/adr/0001-x.md"), "# ADR-0001: X\nFormerly: ADR-0001 in decisions\n"
                                                          "[w](../wiki/w.md)\n")
        self.assertEqual(self.read("docs/wiki/w.md"), "[n](../guide/other.md)\n")
        self.write("src/app.py", "edited by hand\n")
        self.run_docs("move", "--from", "src", "--to", "lib", code=2)
        self.lines("stamp")
        self.assertFalse((self.repo / ".git" / "tempo-docs-touched").exists())
        self.run_docs("move", "--from", "docs/wiki", "--to", "wiki", code=2)


class Merge(Repo):
    def setUp(self):
        super().setUp()
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Accepted\n")
        self.write("decisions/0001-x.md", "# ADR-0001: X\nStatus: Superseded by ADR-0002\n\nSee [y](0002-y.md).\n")
        self.write("decisions/0002-y.md", "# ADR-0002: Y\nStatus: Accepted\nSupersedes: ADR-0001\n")
        self.write("decisions/index.md", "# Decisions\n- [1](0001-x.md)\n")
        self.write("docs/architecture.md", "See [x](../decisions/0001-x.md) and ADR-0001.\n")
        self.write("src/a.py", "# decisions/0002-y.md\n")
        self.commit("one")

    def test_numbered_into_numbered(self):
        out = self.lines("adr", "merge", "--from", "decisions")
        self.assertEqual(out[:3], ["MERGED decisions/0001-x.md -> docs/adr/0003-x.md ADR-0001 -> ADR-0003",
                                   "MERGED decisions/0002-y.md -> docs/adr/0004-y.md ADR-0002 -> ADR-0004",
                                   "LEFT decisions/index.md"])
        self.assertEqual(sorted(l for l in out if l.startswith("RELINKED")),
                         ["RELINKED decisions/index.md:2", "RELINKED docs/adr/0003-x.md:4",
                          "RELINKED docs/architecture.md:1"])
        self.assertEqual(sorted(l for l in out if l.startswith("REF")),
                         ["REF docs/architecture.md:1 ADR-0001", "REF src/a.py:1 decisions/0002-y.md"])
        self.assertEqual(out[-1], "ADR-MERGE: OK 2 REFS 2")
        self.assertEqual(self.read("docs/adr/0003-x.md"),
                         "# ADR-0003: X\nFormerly: ADR-0001 in decisions\nStatus: Superseded by ADR-0004\n\n"
                         "See [y](0004-y.md).\n")
        self.assertEqual(self.read("docs/adr/0004-y.md"),
                         "# ADR-0004: Y\nFormerly: ADR-0002 in decisions\nStatus: Accepted\nSupersedes: ADR-0003\n")
        self.assertEqual(self.read("docs/architecture.md"), "See [x](adr/0003-x.md) and ADR-0001.\n")
        self.assertEqual(self.read("decisions/index.md"), "# Decisions\n- [1](../docs/adr/0003-x.md)\n")

    def test_date_named_into_numbered(self):
        self.write("old/2023-04-12-use-pg.md", "# Use Postgres\nStatus: Accepted\n")
        self.commit("two")
        out = self.lines("adr", "merge", "--from", "old")
        self.assertEqual(out[0], "MERGED old/2023-04-12-use-pg.md -> docs/adr/0003-use-pg.md "
                                 "ADR-2023-04-12 -> ADR-0003")
        self.assertEqual(self.read("docs/adr/0003-use-pg.md"),
                         "# Use Postgres\nFormerly: ADR-2023-04-12 in old\nStatus: Accepted\n")

    def test_dry_run_changes_nothing(self):
        before = self.git("status", "--porcelain")
        out = self.lines("adr", "merge", "--from", "decisions", "--dry-run")
        self.assertEqual(out[-1], "ADR-MERGE: OK 2 REFS 2")
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertFalse((self.repo / "docs/adr/0003-x.md").exists())


class Perf(Repo):
    def test_status_and_merge_stay_fast(self):
        """400 commits, 300 files, 30 docs of 15 citations, 20 ADRs to merge: each call well under 5 s."""
        import random
        import time
        rnd = random.Random(1)
        srcs = [f"src/m{i}/f{j}.py" for i in range(30) for j in range(10)]
        blob = lambda t: f"data {len(t.encode())}\n{t}"
        cmds = ["commit refs/heads/main", "committer t <t@t> 1700000000 +0000", blob("init")]
        cmds += [f"M 644 inline {f}\n" + blob(f"# see decisions/0001-a.md ADR-0001 {f}") for f in srcs]
        for i in range(30):
            cites = " ".join(f"`{c}`" for c in rnd.sample(srcs, 15)) + " " + " ".join(f"`ident_{i}_{n}`" for n in range(100))
            cmds.append(f"M 644 inline docs/d{i:02d}.md\n" + blob(f"# D{i}\n{cites}\n"))
        for i in range(1, 21):
            cmds.append(f"M 644 inline decisions/{i:04d}-a{i}.md\n" + blob(f"# ADR-{i:04d}: A{i}\nStatus: Accepted\n"))
        for k in range(1, 400):
            cmds += ["commit refs/heads/main", f"committer t <t@t> {1700000000 + k} +0000", blob(f"c{k}")]
            cmds += [f"M 644 inline {f}\n" + blob(f"v{k}") for f in rnd.sample(srcs, 3)]
            if k % 40 == 0:
                cmds.append(f"M 644 inline docs/d{k // 40:02d}.md\n" + blob(f"# D\n`{srcs[k % 300]}`\n"))
            if k % 3 == 0:  # docs edited often, still citing many plain identifiers (GONE candidates)
                i = k % 30
                cmds.append(f"M 644 inline docs/d{i:02d}.md\n" + blob(f"# D{i} v{k}\n" + " ".join(f"`ident_{i}_{n}`" for n in range(100)) + "\n"))
        subprocess.run(["git", "-C", str(self.repo), "fast-import", "--quiet"], input="\n".join(cmds) + "\n",
                       capture_output=True, text=True, check=True)
        self.git("reset", "-q", "--hard", "main")
        for args in (("status",), ("adr", "merge", "--from", "decisions", "--dry-run")):
            t = time.monotonic()
            out = self.lines(*args)
            self.assertLess(time.monotonic() - t, 5, args)
            self.assertTrue(out, args)
        self.assertTrue([l for l in self.lines("status") if l.startswith("STALE")])


class LocalHome(Repo):
    """A LOCAL home (.tempo/docs, untracked): acks, the stamp floor, --since, staging and apply, move --local."""
    H = ("--home", ".tempo/docs")

    def setUp(self):
        super().setUp()
        (self.repo / ".git" / "info").mkdir(parents=True, exist_ok=True)
        (self.repo / ".git" / "info" / "exclude").write_text(".tempo/\n")
        self.write("src/a.py", "a\n")
        self.write("src/b.py", "b\n")
        self.write(".tempo/docs/index.md", "# Docs\n- [Arch](arch.md)\n")
        self.write(".tempo/docs/arch.md", "# Arch\n\nUses `src/a.py`.\n\nAnd [b](../../src/b.py).\n")
        self.first = self.commit("one")
        self.task = (self.tmp / "task").resolve()

    def st(self, *args):
        return self.lines("status", *self.H, *args)

    def test_a_local_doc_is_new_until_acked_then_judged_by_content(self):
        self.assertIn("NEW arch.md", self.st())
        self.assertEqual(self.lines("ack", *self.H, "--doc", "arch.md"), ["ACK arch.md 2", "ACKS: 1"])
        acks = json.loads(self.read(".tempo/docs/.acks.json"))
        self.assertEqual((acks["version"], sorted(acks["docs"]["arch.md"]["paths"]), acks["docs"]["arch.md"]["sha"]),
                         (1, ["src/a.py", "src/b.py"], self.first[:12]))
        self.assertEqual(acks["docs"]["arch.md"]["paths"]["src/a.py"], self.git("rev-parse", "HEAD:src/a.py").strip())
        out = self.st()
        self.assertNotIn("NEW arch.md", out)
        self.assertEqual(out[-1], "DOCS: OK")
        self.write("src/a.py", "changed\n")
        self.commit("two")
        self.assertIn("STALE arch.md <- src/a.py (1 commits)", self.st())
        self.write("src/a.py", "a\n")
        self.commit("back")  # the same content as at the ack: current again, whatever the history says
        self.assertEqual(self.st()[-1], "DOCS: OK")
        self.assertEqual(self.lines("ack", *self.H, "--doc", str(self.repo / ".tempo/docs/arch.md"),
                                    "--doc", ".tempo/docs/index.md")[-1], "ACKS: 2")

    def test_the_stamp_floor_judges_unacked_local_docs_and_an_acked_path_can_be_gone(self):
        self.write(".tempo/docs/index.md", f"# Docs\n\n<!-- tempo-docs: refreshed {self.first[:12]} 2026-12-01 -->\n")
        self.write(".tempo/docs/old.md", "Uses `src/old.py`.\n")
        self.write("src/old.py", "x\n")
        self.commit("old")
        self.lines("ack", *self.H, "--doc", "old.md")
        self.write("src/b.py", "b2\n")
        (self.repo / "src/old.py").unlink()
        self.commit("two")
        out = self.st()
        self.assertIn("STALE arch.md <- src/b.py (1 commits)", out)
        self.assertIn("GONE old.md <- src/old.py", out)
        self.assertEqual(out[-1], "DOCS: STALE 2")
        self.assertRegex(self.lines("stamp", *self.H)[0], r"^STAMP: ")  # a stamp acks every doc
        self.assertEqual(sorted(json.loads(self.read(".tempo/docs/.acks.json"))["docs"]),
                         ["arch.md", "index.md", "old.md"])
        self.assertEqual(self.st()[-1], "DOCS: OK")

    def test_since_marks_what_the_task_made_stale_and_counts_the_rest_as_earlier(self):
        self.write(".tempo/docs/api.md", "The API: `src/` and `src/a.py`.\n")
        self.commit("api")
        self.lines("ack", *self.H, "--doc", "arch.md", "--doc", "api.md")
        self.write("src/a.py", "earlier\n")
        base = self.commit("earlier")
        self.write("src/c.py", "new\n")  # inside the cited folder src/
        self.commit("task")
        out = self.st("--since", base)
        self.assertIn("STALE api.md <- src, src/a.py (2 commits) TASK", out)
        self.assertIn("STALE arch.md <- src/a.py (1 commits)", out)
        self.assertEqual(out[-2:], ["DOCS: STALE 2", "TASK-DOCS: 1 EARLIER: 1"])
        res = json.loads(self.run_docs("status", *self.H, "--since", base, "--format", "json"))
        self.assertEqual(([e["task"] for e in res["stale"]], res["task_count"], res["earlier_count"]),
                         ([True, False], 1, 1))
        self.assertEqual(self.st("--since", "HEAD")[-1], "TASK-DOCS: 0 EARLIER: 2")
        self.write("src/c.py", "not committed yet\n")  # an uncommitted change is the task's too
        self.assertEqual(self.st("--since", "HEAD")[-1], "TASK-DOCS: 1 EARLIER: 1")
        self.assertNotIn("TASK-DOCS", "\n".join(self.st()))
        self.run_docs("status", *self.H, "--since", "nope", code=2)

    def test_a_task_worktree_reads_the_main_checkout_s_home(self):
        self.lines("ack", *self.H, "--doc", "arch.md")
        wt = self.tmp / "wt"
        self.git("worktree", "add", "-q", "-b", "feat", str(wt))
        self.assertFalse((wt / ".tempo").exists())
        (wt / "src" / "b.py").write_text("task\n")
        subprocess.run(["git", "-C", str(wt), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "t"],
                       check=True)
        home = (self.repo / ".tempo" / "docs").resolve()
        r = subprocess.run([sys.executable, str(SCRIPT), "status", "--repo", str(wt), "--home", str(home),
                            "--since", self.first], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.splitlines()  # the link ../../src/b.py resolves from where the home sits in its checkout;
        # a local home's docs print from the home
        self.assertIn("STALE arch.md <- src/b.py (1 commits) TASK", out)
        self.assertEqual(out[-1], "TASK-DOCS: 1 EARLIER: 0")
        r = subprocess.run([sys.executable, str(SCRIPT), "adr", "next", "--title", "X", "--repo", str(wt),
                            "--home", str(home)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.stdout, "ADR: adr/0001-x.md NUMBER 0001\n")

    def test_stage_then_apply_merges_three_ways_once(self):
        self.lines("ack", *self.H, "--doc", "arch.md")
        out = self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md", "--doc", ".tempo/docs/index.md")
        new = self.task / "docs" / "new" / "arch.md"
        self.assertEqual(out, [f"STAGED {new}", f"STAGED {self.task / 'docs' / 'new' / 'index.md'}"])
        self.assertEqual(self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md"), [f"STAGED {new}"])
        new.write_text("# Arch\n\nUses `src/a.py`.\n\nAnd [b](../../src/b.py), changed by the task.\n")
        self.write(".tempo/docs/arch.md", "# Architecture\n\nUses `src/a.py`.\n\nAnd [b](../../src/b.py).\n")
        self.assertEqual(self.lines("stage", *self.H, "--task-dir", self.task, "--ack", "index.md"),
                         ["ACK-STAGED index.md"])
        out = self.lines("staged", *self.H, "--task-dir", self.task)
        self.assertEqual(out, ["STAGED arch.md CHANGED", "STAGED index.md UNCHANGED", "ACK index.md", "STAGED: 3"])
        diff = self.run_docs("staged", *self.H, "--task-dir", self.task, "--diff")
        self.assertIn("--- a/arch.md\n+++ b/arch.md\n", diff)
        self.assertIn("+And [b](../../src/b.py), changed by the task.", diff)
        dry = self.lines("apply", *self.H, "--task-dir", self.task, "--dry-run")
        self.assertEqual(dry, ["APPLIED arch.md", "ACKED arch.md", "ACKED index.md", "APPLY: OK 1 CONFLICT 0"])
        self.assertFalse((self.task / "docs" / "applied.json").exists())
        self.write("src/a.py", "merged\n")
        sha = self.commit("the merge commit")
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task, "--sha", sha), dry)
        self.assertEqual(self.read(".tempo/docs/arch.md"),
                         "# Architecture\n\nUses `src/a.py`.\n\nAnd [b](../../src/b.py), changed by the task.\n")
        rec = json.loads((self.task / "docs" / "applied.json").read_text())
        self.assertEqual((rec["sha"], rec["applied"], rec["conflicts"]), (sha[:12], ["arch.md"], []))
        self.assertEqual(json.loads(self.read(".tempo/docs/.acks.json"))["docs"]["arch.md"]["sha"], sha[:12])
        self.assertEqual(self.st()[-1], "DOCS: OK")
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         [f"APPLY: ALREADY {datetime.date.today().isoformat()}"])

    def test_a_conflict_leaves_the_live_doc_and_writes_the_merge_aside(self):
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")
        (self.task / "docs" / "new" / "arch.md").write_text("# Arch by the task\n\nUses `src/a.py`.\n\nAnd [b](../../src/b.py).\n")
        self.write(".tempo/docs/arch.md", "# Arch by someone else\n\nUses `src/a.py`.\n\nAnd [b](../../src/b.py).\n")
        conflict = self.task / "docs" / "conflict" / "arch.md"
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         [f"CONFLICT arch.md {conflict}", "APPLY: OK 0 CONFLICT 1"])
        self.assertTrue(self.read(".tempo/docs/arch.md").startswith("# Arch by someone else"))
        self.assertIn("<<<<<<< live", conflict.read_text())
        (self.repo / ".tempo/docs/arch.md").unlink()
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         ["CONFLICT arch.md live doc gone", "APPLY: OK 0 CONFLICT 1"])

    def test_apply_renumbers_a_new_adr_whose_number_the_live_folder_took(self):
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "adr/0001-use-x.md", "--new")
        self.assertEqual(self.lines("adr", "next", "--title", "Y", *self.H, "--task-dir", self.task),
                         ["ADR: adr/0002-y.md NUMBER 0002"])
        (self.task / "docs" / "new" / "adr" / "0001-use-x.md").write_text("# ADR-0001: Use X\n\nStatus: Accepted\n")
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")
        (self.task / "docs" / "new" / "arch.md").write_text(
            "# Arch\n\nUses `src/a.py`.\n\nAnd [b](../../src/b.py).\n\nSee ADR-0001 in [x](adr/0001-use-x.md).\n")
        self.write(".tempo/docs/adr/0001-other.md", "# ADR-0001: Other\n\nStatus: Accepted\n")
        self.lines("stage", *self.H, "--task-dir", self.task, "--delete", "index.md")
        out = self.lines("apply", *self.H, "--task-dir", self.task)
        adr = (self.repo / ".tempo" / "docs" / "adr").resolve()
        self.assertEqual(out, ["RENUMBERED adr/0001-use-x.md -> adr/0002-use-x.md", "APPLIED adr/0002-use-x.md",
                               "APPLIED arch.md", "DELETED index.md", f"ADR-INDEX: {adr / 'index.md'} 2",
                               "ACKED arch.md", "APPLY: OK 3 CONFLICT 0"])
        self.assertEqual(self.read(".tempo/docs/adr/0002-use-x.md"), "# ADR-0002: Use X\n\nStatus: Accepted\n")
        self.assertTrue(self.read(".tempo/docs/arch.md").endswith("See ADR-0002 in [x](adr/0002-use-x.md).\n"))
        self.assertFalse((self.repo / ".tempo/docs/index.md").exists())
        self.assertIn("| [0002](0002-use-x.md) | Use X | Accepted |", self.read(".tempo/docs/adr/index.md"))

    def test_status_with_the_task_dir_judges_the_staged_copies(self):
        self.lines("ack", *self.H, "--doc", "arch.md")
        self.write("src/a.py", "changed\n")
        self.commit("two")
        self.assertEqual(self.st()[-1], "DOCS: STALE 1")
        self.lines("stage", *self.H, "--task-dir", self.task, "--ack", "arch.md")
        self.assertEqual(self.st("--task-dir", self.task)[-1], "DOCS: OK")
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "new.md", "--new")
        (self.task / "docs" / "new" / "new.md").write_text("[gone](missing.md) [arch](arch.md)\n")
        out = self.st("--task-dir", self.task)
        self.assertIn(f"BROKEN new.md:1 missing.md", out)
        self.lines("stage", *self.H, "--task-dir", self.task, "--delete", "arch.md")
        self.assertNotIn("arch.md", "\n".join(l for l in self.st("--task-dir", self.task) if not l.startswith("BROKEN")))
        self.run_docs("stage", *self.H, "--task-dir", self.task, "--doc", "nope.md", code=2)
        self.run_docs("stage", *self.H, "--task-dir", self.task, "--doc", "../../src/a.py", code=2)

    def test_scope_judges_one_package_and_the_root_docs(self):
        self.write("packages/api/x.ts", "a\n")
        self.write("packages/web/y.ts", "a\n")
        self.write(".tempo/docs/packages/api/index.md", "API: `packages/api/x.ts`\n")
        self.write(".tempo/docs/packages/web/index.md", "Web: `packages/web/y.ts`\n")
        self.write(".tempo/docs/arch.md", "Both: `packages/web/y.ts`\n")
        self.commit("packages")
        self.lines("stamp", *self.H)
        self.write("packages/web/y.ts", "b\n")
        self.commit("web")
        stale = lambda *a: [l.split(" <- ")[0] for l in self.st(*a) if l.startswith("STALE")]
        self.assertEqual(stale(), ["STALE arch.md", "STALE packages/web/index.md"])
        self.assertEqual(stale("--scope", "packages/api"), ["STALE arch.md"])
        self.assertEqual(json.loads(self.run_docs("status", *self.H, "--scope", "packages/api/", "--format", "json"))
                         ["scope"], "packages/api")

    def test_move_local_takes_a_tracked_home_out_of_git(self):
        self.write("docs/index.md", "# Docs\n- [Arch](arch.md) [code](../src/a.py)\n")
        self.write("docs/arch.md", "Uses `src/a.py`, see `docs/index.md`.\n")
        self.write("README.md", "# R\n[docs](docs/index.md)\n")
        self.commit("tracked docs")
        (self.repo / ".git" / "info" / "exclude").write_text("")
        shutil.rmtree(self.repo / ".tempo")
        (self.repo / ".git" / "info" / "exclude").write_text(".tempo/\n")  # git ignores .tempo/, no re-include
        r = subprocess.run([sys.executable, str(SCRIPT), "move", "--from", "docs", "--to", ".tempo/docs2",
                            "--repo", str(self.repo)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 2)  # git mv would keep it tracked: --local only
        self.assertIn("local folder", r.stderr)
        for line in ("!.tempo/", ".tempo/*", "!.tempo/config.yaml", "!.tempo/docs/"):
            self.assertIn(line, r.stderr)
        self.assertEqual(self.git("status", "--porcelain"), "")
        (self.repo / ".git" / "info" / "exclude").write_text("")
        dry = self.lines("move", "--from", "docs", "--to", ".tempo/docs2", "--local", "--dry-run")
        self.assertEqual(dry, ["MOVED docs/arch.md -> .tempo/docs2/arch.md",
                               "MOVED docs/index.md -> .tempo/docs2/index.md",
                               "RELINKED .tempo/docs2/arch.md:1", "RELINKED .tempo/docs2/index.md:2",
                               "REF README.md:2 docs", "EXCLUDED /.tempo/docs2/", "MOVE: OK 2 2 REFS 1"])
        self.assertTrue((self.repo / "docs/index.md").exists())
        self.assertEqual(self.lines("move", "--from", "docs", "--to", ".tempo/docs2", "--local"), dry)
        self.assertEqual(self.read(".tempo/docs2/index.md"), "# Docs\n- [Arch](arch.md) [code](../../src/a.py)\n")
        self.assertEqual(self.read(".tempo/docs2/arch.md"), "Uses `src/a.py`, see `.tempo/docs2/index.md`.\n")
        self.assertEqual(self.read("README.md"), "# R\n[docs](docs/index.md)\n")  # a tracked file is never rewritten
        self.assertFalse((self.repo / "docs").exists())
        self.assertEqual(sorted(self.git("status", "--porcelain").splitlines()),
                         ["D  docs/arch.md", "D  docs/index.md"])  # staged, not committed; the new home is excluded
        self.assertEqual(sorted(json.loads(self.read(".tempo/docs2/.acks.json"))["docs"]), ["arch.md", "index.md"])
        self.assertEqual(self.lines("status", "--home", ".tempo/docs2")[-1], "DOCS: OK")
        self.run_docs("adr", "merge", "--from", ".tempo/docs2", "--adr", "decisions", code=2)
        self.run_docs("move", "--from", ".tempo/docs2", "--to", "x", "--local", code=2)


    def test_move_local_adds_its_exclude_line_once(self):
        self.write("docs/index.md", "# Docs\n")
        self.commit("tracked docs")
        ex = self.repo / ".git" / "info" / "exclude"
        for before, after in (("/.tempo/docs2/\n", "/.tempo/docs2/\n"),  # the line is already there
                              ("x\n/.tempo/docs2/", "x\n/.tempo/docs2/"),  # there, with no final newline
                              ("x", "x\n/.tempo/docs2/\n")):  # absent, no final newline: added on its own line
            with self.subTest(before=before):
                self.git("reset", "-q", "--hard")
                shutil.rmtree(self.repo / ".tempo" / "docs2", ignore_errors=True)
                ex.write_text(before)
                out = self.lines("move", "--from", "docs", "--to", ".tempo/docs2", "--local")
                self.assertIn("EXCLUDED /.tempo/docs2/", out)
                self.assertEqual(ex.read_text(), after)

    def test_staged_adrs_count_for_adr_dup_and_links_take_a_scope(self):
        self.write(".tempo/docs/adr/0001-live.md", "# ADR-0001: Live\n")
        self.write(".tempo/docs/adr/0002-gone.md", "# ADR-0002: Gone\n")
        for k in ("adr/0001-mine.md", "adr/0003-a.md", "adr/0003-b.md", "adr/0002-again.md"):
            self.lines("stage", *self.H, "--task-dir", self.task, "--doc", k, "--new")
        self.lines("stage", *self.H, "--task-dir", self.task, "--delete", "adr/0002-gone.md")
        dups = [l for l in self.st("--task-dir", self.task) if l.startswith("ADR-DUP")]
        self.assertEqual(dups, ["ADR-DUP 0001 adr/0001-live.md adr/0001-mine.md",
                                "ADR-DUP 0003 adr/0003-a.md adr/0003-b.md"])  # a deleted live ADR frees its number
        self.assertFalse([l for l in self.st() if l.startswith("ADR-DUP")])
        self.write(".tempo/docs/packages/api/index.md", "[x](missing.md)\n")
        self.write(".tempo/docs/packages/web/index.md", "[y](missing.md)\n")
        self.assertEqual(self.lines("links", *self.H, "--scope", "packages/api"),
                         ["BROKEN packages/api/index.md:1 missing.md", "LINKS: BROKEN 1"])
        self.assertEqual(self.lines("links", *self.H)[-1], "LINKS: BROKEN 2")


class TrackedStamp(Repo):
    """The stamp file of a tracked home: each cited folder is recorded file by file, with no commit sha and no date."""

    def stamped(self):
        for name in ("a", "b", "sub/c"):
            self.write(f"src/{name}.py", "0\n")
        self.write("docs/index.md", "# Docs\n- [Arch](arch.md)\n")
        self.write("docs/arch.md", "The code lives in `src/`; the entry is `src/a.py`.\n")
        self.commit("base")
        self.lines("stamp")
        self.commit("docs: refresh")

    def entry(self, home="docs"):
        return json.loads(self.read(f"{home}/.acks.json"))["docs"]["arch.md"]

    def oid(self, path):
        return self.git("rev-parse", f"HEAD:{path}").strip()

    def test_a_tracked_entry_holds_the_files_of_a_folder_and_no_commit(self):
        self.stamped()
        self.assertEqual(self.entry(), {"paths": {
            "src": {n: self.oid(f"src/{n}") for n in ("a.py", "b.py", "sub/c.py")},
            "src/a.py": self.oid("src/a.py")}})
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_a_cited_folder_that_holds_the_home_merges_clean_and_reads_current(self):
        names = "abcdefghij"
        for name in names:
            self.write(f"pkg/src/{name}.py", "0\n")
        self.write("pkg/docs/index.md", "# Docs\n- [Arch](arch.md)\n")
        self.write("pkg/docs/arch.md", "The package is `pkg/`.\n")
        self.commit("base")
        home = ("--home", "pkg/docs")
        status = lambda: self.lines("status", *home)[-1]
        self.lines("stamp", *home)
        self.commit("docs: refresh")
        self.assertEqual(status(), "DOCS: OK")
        self.lines("ack", *home, "--doc", "arch.md")
        self.commit("docs: confirm docs current")
        self.assertEqual(status(), "DOCS: OK")
        entry = json.loads(self.read("pkg/docs/.acks.json"))["docs"]["arch.md"]
        self.assertEqual(sorted(entry["paths"]["pkg"]), [f"src/{n}.py" for n in names])
        for branch, name in (("one", "a"), ("two", "j")):
            self.git("checkout", "-q", "-b", branch, "main")
            self.write(f"pkg/src/{name}.py", "1\n")
            self.commit(branch)
            self.assertEqual(status(), "DOCS: STALE 1")
            self.lines("ack", *home, "--doc", "arch.md")
            self.commit("docs: confirm docs current")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--squash", "one")
        self.commit("one (squashed)")
        self.git("checkout", "-q", "two")
        self.git("rebase", "-q", "main")  # raises on a conflict
        self.assertEqual(status(), "DOCS: OK")

    def test_a_folder_whose_files_are_all_left_out_is_an_empty_map(self):
        self.write("pkg/docs/arch.md", "See `pkg/`.\n")
        self.commit("base")
        self.lines("ack", "--home", "pkg/docs", "--doc", "arch.md")
        self.commit("docs: confirm docs current")
        self.assertEqual(json.loads(self.read("pkg/docs/.acks.json"))["docs"]["arch.md"], {"paths": {"pkg": {}}})
        self.assertEqual(self.lines("status", "--home", "pkg/docs")[-1], "DOCS: OK")

    def holding(self, *adr):
        """A home inside a cited folder: arch.md cites pkg/, lib.md cites lib/, both stamped."""
        for path in ("pkg/src/a.py", "pkg/src/b.py", "lib/x.py"):
            self.write(path, "0\n")
        self.write("pkg/docs/index.md", "# Docs\n- [Arch](arch.md)\n- [Lib](lib.md)\n")
        self.write("pkg/docs/arch.md", "The package is `pkg/`.\n")
        self.write("pkg/docs/lib.md", "The library is `lib/`.\n")
        self.commit("base")
        args = ("--home", "pkg/docs", *adr)
        self.lines("stamp", *args)
        self.commit("docs: refresh")
        return args

    def change_lib_then_ack(self, args):
        self.write("lib/x.py", "1\n")
        self.commit("lib")
        self.lines("ack", *args, "--doc", "lib.md")
        self.commit("docs: confirm docs current")

    def test_a_commit_of_only_the_stamp_file_is_no_change_of_the_folder_that_holds_it(self):
        args = self.holding()
        self.write("pkg/src/a.py", "1\n")
        self.write("pkg/docs/arch.md", "The package is `pkg/`, edited.\n")
        self.commit("code and doc")
        self.assertEqual(self.lines("status", *args)[-1], "DOCS: OK")
        self.change_lib_then_ack(args)
        self.assertEqual(self.lines("status", *args)[-1], "DOCS: OK")
        self.write("pkg/src/b.py", "1\n")
        self.commit("code alone")
        self.assertEqual(self.lines("status", *args)[-1], "DOCS: STALE 1")

    def test_a_commit_of_only_an_area_adr_is_no_change_of_its_folder(self):
        args = self.holding("--adr", "pkg/docs/adr", "--adr", "pkg/adr")
        (self.repo / "pkg/docs/.acks.json").unlink()
        self.commit("history alone judges")
        self.write("pkg/adr/0001-x.md", "# ADR-0001 X\n")
        self.commit("adr")
        self.assertEqual(self.lines("status", *args)[-1], "DOCS: OK")

    def test_a_stamp_only_commit_of_the_task_does_not_tag_a_folder_stale_before_it(self):
        args = self.holding()
        self.write("pkg/src/a.py", "1\n")
        self.write("lib/x.py", "1\n")
        base = self.commit("before the task")
        self.lines("ack", *args, "--doc", "lib.md")
        self.commit("docs: confirm docs current")
        line = next(l for l in self.lines("status", *args, "--since", base) if l.startswith("STALE "))
        self.assertIn("pkg/docs/arch.md <- pkg", line)
        self.assertFalse(line.endswith(" TASK"), line)

    def test_status_resolves_no_more_paths_for_a_larger_cited_folder(self):
        spec = importlib.util.spec_from_file_location("tempo_docs_counted", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        calls, real = [], mod.rel
        mod.rel = lambda repo, p: calls.append(p) or real(repo, p)

        def count(files):
            for n in range(files):
                self.write(f"src/{n}.py", "0\n")
            self.commit(f"{files} files")
            self.lines("stamp")
            self.commit("docs: refresh")
            calls.clear()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(mod.main(["status", "--repo", str(self.repo)]), 0)
            self.assertTrue(out.getvalue().endswith("DOCS: OK\n"), out.getvalue())
            return len(calls)

        self.write("docs/index.md", "# Docs\n- [Arch](arch.md)\n")
        self.write("docs/arch.md", "The code lives in `src/`.\n")
        self.assertEqual(count(2), count(50))

    def test_a_cited_path_the_commit_lacks_stays_gone(self):
        self.stamped()
        self.write("docs/arch.md", "See `src/new.py`.\n")
        self.commit("docs: cite")
        self.write("src/new.py", "n\n")  # on the disk only
        self.lines("ack", "--doc", "docs/arch.md")
        self.assertEqual(self.entry()["paths"], {"src/new.py": "GONE"})

    def test_a_file_changed_added_or_deleted_in_a_cited_folder_is_stale_until_acked(self):
        self.stamped()
        self.write("docs/arch.md", "The code lives in `src/`.\n")
        self.commit("docs: folder only")
        self.lines("ack", "--doc", "docs/arch.md")
        self.commit("docs: confirm docs current")
        for what, change in (("change", lambda: self.write("src/sub/c.py", "1\n")),
                             ("addition", lambda: self.write("src/new.py", "1\n")),
                             ("deletion", lambda: (self.repo / "src/b.py").unlink())):
            with self.subTest(what):
                change()
                self.commit(what)
                self.assertEqual(self.lines("status")[-1], "DOCS: STALE 1")
                self.lines("ack", "--doc", "docs/arch.md")
                self.commit("docs: confirm docs current")
                self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_a_stamp_file_with_tree_ids_is_still_read(self):
        self.write("src/a.py", "0\n")
        self.write("docs/arch.md", "The code lives in `src/`.\n")
        self.commit("base")
        self.write("src/a.py", "1\n")
        sha = self.commit("code")
        self.assertIn("STALE docs/arch.md <- src (1 commits)", self.lines("status"))  # the history alone
        old = {"version": 1, "docs": {"arch.md": {"sha": sha[:12], "date": "2026-01-01",
                                                  "paths": {"src": self.oid("src")}}}}
        self.write("docs/.acks.json", json.dumps(old))
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")

    def test_a_local_home_and_a_moved_one_keep_the_commit_and_the_tree_id(self):
        self.stamped()
        self.lines("move", "--from", "docs", "--to", ".tempo/docs", "--local")
        e = self.entry(".tempo/docs")
        self.assertEqual(sorted(e), ["date", "paths", "sha"])
        self.assertEqual(e["paths"]["src"], self.oid("src"))


class StampConflictText(unittest.TestCase):
    """The rule for a rebase that conflicts only on a tracked home's stamp file, as the plugin's docs tell it."""
    PLUGIN = SCRIPT.parents[3]

    def text(self, path, start, end):
        t = (self.PLUGIN / path).read_text(encoding="utf-8")
        a = t.index(start)
        return t[a:t.index(end, a + len(start))]

    def test_the_integrator_takes_the_base_file_and_acks_again(self):
        rule = self.text("agents/integrator.md", "4. On a conflict:", "4.1 Docs step")
        step = self.text("agents/integrator.md", "4. ACK list", "## Running commands")
        for words in ("ACTIVE or INACTIVE", "UPDATE on or off", "git checkout <that commit> -- <home>/.acks.json",
                      "`--ours`", "git rebase --skip"):
            self.assertIn(words, rule)
        for words in ("-base", "ACK-SKIPPED <doc>: stale on the base", "docs: confirm docs current",
                      "on the replayed tip", "stale on the task's tip",
                      "cited paths differ", "names the same `paths`"):
            self.assertIn(words, step)
        self.assertNotIn("take the union", rule)
        reply = self.text("agents/integrator.md", "## Reply", "Refused write")
        for words in ("stale on the base", "stale on the task's tip", "cited paths differ"):
            self.assertIn(words, reply)
        self.assertIn(".acks.json", self.text("agents/integrator.md", "5.0.0 NONE", "5.0 FULL"))

    def test_the_docs_skill_no_longer_takes_the_union(self):
        rule = self.text("skills/docs/SKILL.md", "- 7.5.6 Integrator", "- 7.5.7")
        self.assertIn("git checkout <that commit> -- <home>/.acks.json", rule)
        for words in ("or on the replayed tip", "cited paths differ", "names the same `paths`"):
            self.assertIn(words, rule)
        self.assertNotIn("take the union", rule)

    def test_a_stamp_only_update_is_not_retested(self):
        step = self.text("skills/orchestrator/SKILL.md", "- 2.5 `CONFLICT:`", "- 2.6 `CLOSED:`")
        for words in ("stamp-moves.txt", ".acks.json", "resolved paths", "ACK-SKIPPED", "no QA"):
            self.assertIn(words, step)
        audit = self.text("agents/verifier.md", "## Mode AUDIT", "4. Repro guard")
        self.assertEqual(audit.count("stamp-moves.txt") >= 2, True, audit)

    def test_a_stamp_only_skip_needs_no_other_unchecked_change(self):
        step = self.text("skills/orchestrator/SKILL.md", "- 2.5 `CONFLICT:`", "- 2.6 `CLOSED:`")
        for words in ("sole change since the last QA-checked head", "doc-only move", "append `<R> <FROM>`",
                      "a CI round that also changes code still runs its QA before its push"):
            self.assertIn(words, step)


class OfferText(unittest.TestCase):
    """The legacy-home offer and the TRACKED-home wording in the plugin's own docs."""
    PLUGIN = SCRIPT.parents[3]

    def text(self, path):
        return (self.PLUGIN / path).read_text(encoding="utf-8")

    def test_the_legacy_offer_has_three_choices(self):
        skill = self.text("skills/docs/SKILL.md")
        offer = skill[skill.index("4.0.6 Legacy home"):skill.index("4.0.7 Monorepo")]
        cmd = self.text("commands/docs.md")
        step = cmd[cmd.index("4.3 `legacy_home`"):cmd.index("\n5.")]
        proj = self.text("docs/project-docs.md")
        para = proj[proj.index("A repo with a `docs/` home"):proj.index("Docs kept elsewhere")]
        for name, t in (("SKILL 4.0.6", offer), ("commands/docs.md 4.3", step), ("project-docs.md", para)):
            for word in (".tempo/docs", "!.tempo/docs/", "tracked"):
                self.assertIn(word, t, name)
        self.assertIn("three choices", offer)
        self.assertIn("move --from docs --to .tempo/docs --dry-run", offer)
        self.assertIn("move --from docs --to .tempo/docs --dry-run", step)

    def test_a_tracked_tempo_docs_is_documented_as_tracked(self):
        skill = self.text("skills/docs/SKILL.md")
        line = next(l for l in skill.splitlines() if l.startswith("  - 1.6.1 LOCAL"))
        self.assertIn("re-include", line)
        self.assertIn("TRACKED", line)
        self.assertIn("re-include", next(l for l in skill.splitlines() if l.startswith("  - 1.6.3 TRACKED")))
        doc = self.text("skills/docs/scripts/tempo_docs.py")
        self.assertIn("re-includes", doc[:doc.index("import ")])  # the module docstring
        self.assertIn("re-include", self.text("docs/project-docs.md"))


class Acks(Repo):
    def test_an_ack_survives_a_squash_merge_of_a_tracked_home(self):
        self.write("src/a.py", "a\n")
        self.write("docs/a.md", "Uses `src/a.py`.\n")
        self.commit("one")
        self.git("checkout", "-q", "-b", "feat")
        self.write("src/a.py", "b\n")
        self.commit("code")
        self.assertEqual(self.lines("ack", "--doc", "docs/a.md"), ["ACK a.md 1", "ACKS: 1"])
        self.commit("docs: confirm docs current")
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--squash", "feat")
        self.commit("feat (squashed)")
        self.assertEqual(self.lines("status")[-1], "DOCS: OK")  # the history alone says STALE
        (self.repo / "docs/.acks.json").unlink()
        self.assertIn("STALE docs/a.md <- src/a.py (1 commits)", self.lines("status"))


class Workspace(Repo):
    def test_the_workspace_layer_judges_each_citation_in_its_repo(self):
        ws = self.tmp / "ws"
        for name in ("api", "web"):
            r = ws / name
            subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
            (r / "src").mkdir()
            (r / "src" / "x.ts").write_text("a\n")
            g = ["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run([*g, "add", "-A"], check=True)
            subprocess.run([*g, "commit", "-qm", "one"], check=True)
        (ws / ".tempo" / "docs").mkdir(parents=True)
        (ws / ".tempo" / "docs" / "contracts.md").write_text("`api/src/x.ts` feeds `web/src/x.ts`; not `other/y.ts`.\n")
        run = lambda *a: subprocess.run([sys.executable, str(SCRIPT), *a, "--workspace", str(ws)], capture_output=True,
                                        text=True, encoding="utf-8").stdout.splitlines()
        self.assertIn("NEW contracts.md", run("status"))
        self.assertEqual(run("ack", "--doc", "contracts.md"), ["ACK contracts.md 2", "ACKS: 1"])
        self.assertEqual(run("status")[-1], "DOCS: OK")
        (ws / "api" / "src" / "x.ts").write_text("b\n")
        subprocess.run(["git", "-C", str(ws / "api"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam",
                        "two"], check=True)
        out = run("status")
        self.assertEqual([l.split(" (")[0] for l in out if l.startswith("STALE")],
                         ["STALE contracts.md <- api/src/x.ts"])
        self.assertEqual(out[-1], "DOCS: STALE 1")
        home, task = ws / ".tempo" / "docs", (self.tmp / "wtask").resolve()
        r = subprocess.run([sys.executable, str(SCRIPT), "stage", "--task-dir", str(task), "--home", str(home),
                            "--layer", "workspace", "--doc", "contracts.md"], capture_output=True, text=True, encoding="utf-8", cwd=str(ws))
        self.assertEqual(r.stdout, f"STAGED {task / 'docs-workspace' / 'new' / 'contracts.md'}\n", r.stderr)  # no --repo
        (task / "docs-workspace" / "new" / "contracts.md").write_text("`api/src/x.ts` (v2) feeds `web/src/x.ts`.\n")
        self.assertEqual(run("apply", "--task-dir", str(task)), ["APPLIED contracts.md", "ACKED contracts.md",
                                                                 "APPLY: OK 1 CONFLICT 0"])
        self.assertEqual(run("status")[-1], "DOCS: OK")


class Review(Repo):
    """Fixes from the review of the local docs change (PR #181)."""
    H = ("--home", ".tempo/docs")

    def setUp(self):
        Repo.setUp(self)
        (self.repo / ".git" / "info" / "exclude").write_text(".tempo/\n")
        self.write("src/a.py", "a\n")
        self.write(".tempo/docs/arch.md", "Uses `src/a.py`.\n")
        self.first = self.commit("one")
        self.task = (self.tmp / "task").resolve()

    def st(self, *args, home=H):
        return self.lines("status", *home, *args)

    def test_1_a_doc_only_delivery_of_a_tracked_doc_is_current_once_acked(self):
        self.write("docs/a.md", "Uses `src/a.py`.\n")
        base = self.commit("doc")
        self.write("src/a.py", "task\n")
        self.commit("code")
        self.write("docs/a.md", "Uses `src/a.py`, now tasked.\n")
        self.commit("docs: deliver")  # the doc alone: the history still counts the code commit
        self.assertTrue(any(re.match(r"STALE docs/a.md <- src/a.py \(\d+ commits\) TASK$", l)
                            for l in self.st("--since", base, home=())))
        self.lines("ack", "--doc", "docs/a.md")
        self.commit("docs: confirm docs current")
        self.assertEqual(self.st("--since", base, home=())[-2:], ["DOCS: OK", "TASK-DOCS: 0 EARLIER: 0"])
        self.write("src/a.py", "fix round\n")
        self.commit("fix")  # stale again: the ack holds the code it saw
        self.assertTrue(any(re.match(r"STALE docs/a.md <- src/a.py \(\d+ commits\) TASK$", l)
                            for l in self.st("--since", base, home=())))

    def test_1_ack_reads_a_tracked_doc_at_its_sha(self):
        self.write("src/b.py", "b\n")
        self.write("docs/a.md", "Uses `src/a.py`.\n")
        first = self.commit("doc")
        self.write("docs/a.md", "Uses `src/a.py` and `src/b.py`.\n")  # not committed
        self.assertEqual(self.lines("ack", "--doc", "docs/a.md", "--sha", first), ["ACK a.md 1", "ACKS: 1"])

    def test_2_a_confirmed_doc_is_judged_from_its_baseline_so_a_fix_round_shows(self):
        self.lines("ack", *self.H, "--doc", "arch.md")
        base = self.git("rev-parse", "HEAD").strip()
        self.write("src/a.py", "task\n")
        self.commit("task")
        self.lines("stage", *self.H, "--task-dir", self.task, "--ack", "arch.md")
        stage = json.loads((self.task / "docs" / "stage.json").read_text())
        self.assertEqual(sorted(stage["docs"]["arch.md"]["paths"]), ["src/a.py"])
        self.assertEqual(self.st("--since", base, "--task-dir", self.task)[-1], "TASK-DOCS: 0 EARLIER: 0")
        self.write("src/a.py", "fix round\n")
        self.commit("fix round")
        self.assertIn("STALE arch.md <- src/a.py (1 commits) TASK", self.st("--since", base, "--task-dir", self.task))
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")  # staged again: a new baseline
        (self.task / "docs" / "new" / "arch.md").write_text("Uses `src/a.py`, after the fix round.\n")
        self.assertEqual(self.st("--since", base, "--task-dir", self.task)[-1], "TASK-DOCS: 0 EARLIER: 0")

    def test_3_apply_lands_copies_staged_after_a_clean_apply_once_each(self):
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")
        (self.task / "docs" / "new" / "arch.md").write_text("Uses `src/a.py`. First PR.\n")
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task)[-1], "APPLY: OK 1 CONFLICT 0")
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task)[-1][:15], "APPLY: ALREADY ")
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")  # a follow-up PR of the task
        (self.task / "docs" / "new" / "arch.md").write_text("Uses `src/a.py`. First PR. Follow-up.\n")
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "notes.md", "--new")
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         ["SKIPPED notes.md empty", "APPLIED arch.md", "ACKED arch.md", "APPLY: OK 1 CONFLICT 0"])
        self.assertEqual(self.read(".tempo/docs/arch.md"), "Uses `src/a.py`. First PR. Follow-up.\n")
        self.assertFalse((self.repo / ".tempo/docs/notes.md").exists())
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task)[-1][:15], "APPLY: ALREADY ")
        self.write("src/a.py", "later\n")
        self.commit("later")
        self.lines("stage", *self.H, "--task-dir", self.task, "--ack", "arch.md")  # a later confirmation lands too
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         ["SKIPPED notes.md empty", "ACKED arch.md", "APPLY: OK 0 CONFLICT 0"])

    def test_nit_a_staged_deletion_of_a_doc_changed_since_is_a_conflict(self):
        self.lines("stage", *self.H, "--task-dir", self.task, "--delete", "arch.md")
        self.write(".tempo/docs/arch.md", "Uses `src/a.py`, edited on main.\n")
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         ["CONFLICT arch.md live doc changed", "APPLY: OK 0 CONFLICT 1"])
        self.assertTrue((self.repo / ".tempo/docs/arch.md").exists())

    def test_9_an_ack_main_made_after_the_task_s_base_is_not_earlier_staleness(self):
        self.lines("ack", *self.H, "--doc", "arch.md")
        wt = self.tmp / "wt"
        self.git("worktree", "add", "-q", "-b", "feat", str(wt))
        self.write("src/a.py", "main moved on\n")
        self.commit("main")
        self.lines("ack", *self.H, "--doc", "arch.md")  # acked at main's newer HEAD
        home = str((self.repo / ".tempo" / "docs").resolve())
        run = lambda: subprocess.run([sys.executable, str(SCRIPT), "status", "--repo", str(wt), "--home", home,
                                      "--since", self.first], capture_output=True, text=True,
                                     encoding="utf-8").stdout.splitlines()
        self.assertEqual(run()[-2:], ["DOCS: OK", "TASK-DOCS: 0 EARLIER: 0"])
        (wt / "src" / "a.py").write_text("task\n")
        subprocess.run(["git", "-C", str(wt), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "t"],
                       check=True)
        self.assertIn("STALE arch.md <- src/a.py (1 commits) TASK", run())

    def test_nit_a_tracked_tempo_docs_folder_is_a_tracked_home(self):
        self.git("add", "-f", ".tempo/docs/arch.md")
        self.commit("track it")
        self.assertFalse(json.loads(self.run_docs("status", *self.H, "--format", "json"))["home"]["local"])
        self.assertIn("arch.md", self.read(".tempo/docs/arch.md") + "arch.md")

    def test_7_a_package_run_works_from_the_toplevel_home_with_its_scope(self):
        self.write("packages/api/x.ts", "a\n")
        self.write("packages/web/y.ts", "a\n")
        self.write(".tempo/docs/packages/api/index.md", "API: `packages/api/x.ts`\n")
        self.write(".tempo/docs/packages/web/index.md", "Web: `packages/web/y.ts`\n")
        self.commit("packages")
        home = str((self.repo / ".tempo" / "docs").resolve())
        self.lines("ack", "--home", home, "--doc", "packages/api/index.md", "--doc", "packages/web/index.md")
        self.write("packages/api/x.ts", "b\n")
        self.write("packages/web/y.ts", "b\n")
        self.commit("both")
        r = subprocess.run([sys.executable, str(SCRIPT), "status", "--repo", str(self.repo / "packages" / "api"),
                            "--home", home], capture_output=True, text=True, encoding="utf-8")
        stale = [l for l in r.stdout.splitlines() if l.startswith("STALE")]
        self.assertEqual(stale, ["STALE packages/api/index.md <- packages/api/x.ts (1 commits)"], r.stderr)
        r = subprocess.run([sys.executable, str(SCRIPT), "adr", "next", "--title", "X", "--repo",
                            str(self.repo / "packages" / "api"), "--home", home], capture_output=True, text=True)
        self.assertEqual(r.stdout, "ADR: adr/0001-x.md NUMBER 0001\n")


class ReviewWorkspace(Repo):
    def test_5_6_stamp_since_and_per_repo_ack_shas_in_a_workspace(self):
        ws = self.tmp / "ws"
        for name in ("api", "web"):
            r = ws / name
            subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
            (r / "x.ts").write_text("a\n")
            for msg in ("one", "two"):
                (r / "y.ts").write_text(msg)
                subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
                subprocess.run(["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg],
                               check=True)
        (ws / ".tempo" / "docs").mkdir(parents=True)
        (ws / ".tempo" / "docs" / "index.md").write_text("# Workspace\n")
        (ws / ".tempo" / "docs" / "contracts.md").write_text("`api/x.ts` feeds `web/x.ts`.\n")
        run = lambda *a: subprocess.run([sys.executable, str(SCRIPT), *a, "--workspace", str(ws)], capture_output=True,
                                        text=True, encoding="utf-8")
        out = run("stamp")
        self.assertRegex(out.stdout, r"^STAMP: 0{12} \d{4}-\d{2}-\d{2}\n$", out.stderr)
        acks = json.loads((ws / ".tempo" / "docs" / ".acks.json").read_text())["docs"]["contracts.md"]
        head = lambda n: subprocess.run(["git", "-C", str(ws / n), "rev-parse", "HEAD"], capture_output=True,
                                        text=True).stdout.strip()
        self.assertEqual(acks["repos"], {"api": head("api")[:12], "web": head("web")[:12]})
        self.assertEqual(run("status").stdout.splitlines()[-1], "DOCS: OK")
        base = head("api")
        (ws / "api" / "x.ts").write_text("b\n")
        subprocess.run(["git", "-C", str(ws / "api"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam",
                        "change"], check=True)
        out = run("status", "--since", f"api={base}", "--since", f"web={head('web')}").stdout.splitlines()
        self.assertIn("STALE .tempo/docs/contracts.md <- api/x.ts (1 commits) TASK".replace(".tempo/docs/", ""), out)
        self.assertEqual(out[-1], "TASK-DOCS: 1 EARLIER: 0")
        self.assertEqual(run("status", "--since", "nope=abc").returncode, 2)


class Review2(Repo):
    """Round 2 of the review of PR #181."""
    H = Review.H

    def setUp(self):
        Review.setUp(self)

    def st(self, *args):
        return self.lines("status", *self.H, *args)

    def test_2_a_known_conflict_is_reported_once_and_resolved_by_hand(self):
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")
        (self.task / "docs" / "new" / "arch.md").write_text("Uses `src/a.py`, by the task.\n")
        self.write(".tempo/docs/arch.md", "Uses `src/a.py`, by main.\n")
        conflict = self.task / "docs" / "conflict" / "arch.md"
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         [f"CONFLICT arch.md {conflict}", "APPLY: OK 0 CONFLICT 1"])
        today = datetime.date.today().isoformat()
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task),
                         [f"CONFLICT-KNOWN arch.md {conflict}", f"APPLY: ALREADY {today}"])
        self.write(".tempo/docs/arch.md", "Uses `src/a.py`, by main and the task.\n")  # Jorge merges it by hand
        sha = self.commit("merge")
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task, "--resolved", "arch.md", "--sha", sha),
                         ["RESOLVED arch.md", "APPLY: OK 0 CONFLICT 0"])
        self.assertEqual(json.loads(self.read(".tempo/docs/.acks.json"))["docs"]["arch.md"]["sha"], sha[:12])
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task), [f"APPLY: ALREADY {today}"])
        self.assertEqual(self.read(".tempo/docs/arch.md"), "Uses `src/a.py`, by main and the task.\n")
        self.run_docs("apply", *self.H, "--task-dir", self.task, "--resolved", "nope.md", code=2)

    def test_3_a_restage_after_the_code_commit_refreshes_the_baseline_and_keeps_the_copy(self):
        base = self.first
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")
        copy = self.task / "docs" / "new" / "arch.md"
        copy.write_text("Uses `src/a.py`, the new way.\n")
        self.write("src/a.py", "the new way\n")
        self.commit("code after the doc")
        self.assertIn("STALE arch.md <- src/a.py (1 commits) TASK", self.st("--since", base, "--task-dir", self.task))
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")
        self.assertEqual(copy.read_text(), "Uses `src/a.py`, the new way.\n")
        self.assertEqual(self.st("--since", base, "--task-dir", self.task)[-1], "TASK-DOCS: 0 EARLIER: 0")

    def test_4_each_layer_stages_in_its_own_folder(self):
        pkg = self.repo / "packages" / "api" / ".tempo" / "docs"
        pkg.mkdir(parents=True)
        (pkg / "arch.md").write_text("Package: `src/a.py`.\n")
        P = ("--home", str(pkg), "--layer", "package")
        self.lines("stage", *self.H, "--task-dir", self.task, "--doc", "arch.md")
        self.assertEqual(self.lines("stage", *P, "--task-dir", self.task, "--doc", "arch.md"),
                         [f"STAGED {self.task / 'docs-package' / 'new' / 'arch.md'}"])
        (self.task / "docs" / "new" / "arch.md").write_text("Root, by the task.\n")
        (self.task / "docs-package" / "new" / "arch.md").write_text("Package, by the task.\n")
        self.assertEqual(self.lines("staged", *P, "--task-dir", self.task), ["STAGED arch.md CHANGED", "STAGED: 1"])
        self.assertEqual(self.lines("apply", *P, "--task-dir", self.task)[-1], "APPLY: OK 1 CONFLICT 0")
        self.assertEqual(((pkg / "arch.md").read_text(), self.read(".tempo/docs/arch.md")),
                         ("Package, by the task.\n", "Uses `src/a.py`.\n"))
        self.assertEqual(self.lines("apply", *self.H, "--task-dir", self.task)[-1], "APPLY: OK 1 CONFLICT 0")
        self.assertEqual(self.read(".tempo/docs/arch.md"), "Root, by the task.\n")

    def test_6_relative_home_and_adr_of_a_package_run_are_toplevel_relative(self):
        (self.repo / "packages" / "api").mkdir(parents=True)
        self.write("packages/api/x.ts", "a\n")
        self.commit("pkg")
        r = subprocess.run([sys.executable, str(SCRIPT), "adr", "next", "--title", "X", "--repo",
                            str(self.repo / "packages" / "api"), "--home", ".tempo/docs", "--adr", ".tempo/docs/decisions"],
                           capture_output=True, text=True)
        self.assertEqual(r.stdout, "ADR: decisions/0001-x.md NUMBER 0001\n", r.stderr)


class Review2Workspace(Repo):
    def test_5_since_reads_a_repo_s_task_commits_in_its_worktree(self):
        ws = self.tmp / "ws"
        api = ws / "api"
        subprocess.run(["git", "init", "-q", "-b", "main", str(api)], check=True)
        (api / "x.ts").write_text("a\n")
        g = ["git", "-C", str(api), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*g, "add", "-A"], check=True)
        subprocess.run([*g, "commit", "-qm", "one"], check=True)
        base = subprocess.run([*g, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        wt = self.tmp / "api-task"
        subprocess.run([*g, "worktree", "add", "-q", "-b", "task", str(wt)], check=True)
        (ws / ".tempo" / "docs").mkdir(parents=True)
        (ws / ".tempo" / "docs" / "contracts.md").write_text("`api/x.ts` is the contract.\n")
        run = lambda *a: subprocess.run([sys.executable, str(SCRIPT), *a, "--workspace", str(ws)], capture_output=True,
                                        text=True, encoding="utf-8").stdout.splitlines()
        run("ack", "--doc", "contracts.md")
        (wt / "x.ts").write_text("task\n")
        subprocess.run(["git", "-C", str(wt), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "t"],
                       check=True)
        self.assertEqual(run("status", "--since", f"api={base}")[-2:], ["DOCS: OK", "TASK-DOCS: 0 EARLIER: 0"])
        out = run("status", "--since", f"api={base}@{wt}")
        self.assertIn("STALE contracts.md <- api/x.ts (1 commits) TASK", out)
        self.assertEqual(out[-1], "TASK-DOCS: 1 EARLIER: 0")
        task = (self.tmp / "parent").resolve()  # the task re-stages its edited copy: the baseline is the worktree's
        stage = lambda *a: run("stage", "--task-dir", str(task), "--home", str(ws / ".tempo" / "docs"), *a)
        stage("--doc", "contracts.md")
        (task / "docs-workspace" / "new" / "contracts.md").write_text("`api/x.ts` is the contract, as the task made it.\n")
        stage("--doc", "contracts.md")  # at the main checkout: the task's commit is not in it
        since = ("--since", f"api={base}@{wt}", "--task-dir", str(task))
        self.assertIn("STALE contracts.md <- api/x.ts (1 commits) TASK", run("status", *since))
        stage("--doc", "contracts.md", "--worktree", f"api={wt}")
        self.assertEqual(run("status", *since)[-2:], ["DOCS: OK", "TASK-DOCS: 0 EARLIER: 0"])
        sha = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
        self.assertEqual(json.loads((task / "docs-workspace" / "stage.json").read_text())["docs"]["contracts.md"]
                         ["repos"], {"api": sha.strip()[:12]})
        self.assertEqual(run("ack", "--doc", "contracts.md", "--worktree", f"api={wt}"), ["ACK contracts.md 1", "ACKS: 1"])
        self.assertEqual(run("status", "--since", f"api={base}@{wt}")[-1], "TASK-DOCS: 0 EARLIER: 0")
        bad = subprocess.run([sys.executable, str(SCRIPT), "ack", "--doc", "contracts.md", "--worktree", "nope=/x",
                              "--workspace", str(ws)], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)


class Templates(unittest.TestCase):
    def test_every_layout_doc_has_a_template(self):
        names = {"index", "charter", "architecture", "conventions", "domain", "api", "design-system", "workflow",
                 "troubleshooting", "challenges", "adr", "adr-index"}
        for n in names:
            self.assertTrue((TEMPLATES / f"{n}.md").is_file(), n)
        for n in ("index", "personas", "journeys", "features", "strategy"):
            self.assertTrue((TEMPLATES / "product" / f"{n}.md").is_file(), n)

    def test_adr_template_matches_the_format(self):
        text = (TEMPLATES / "adr.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# ADR-"))
        self.assertIn("Status: ", text)
        for h in ("Context", "Decision", "Rationale", "Consequences", "Alternatives considered"):
            self.assertIn(f"\n## {h}\n", text)
        self.assertIn("<!-- tempo-docs:adr-index -->", (TEMPLATES / "adr-index.md").read_text(encoding="utf-8"))

    def test_no_template_carries_a_stamp(self):
        for p in TEMPLATES.rglob("*.md"):
            self.assertNotRegex(p.read_text(encoding="utf-8"), r"tempo-docs: refreshed [0-9a-f]", p.name)


if __name__ == "__main__":
    unittest.main()
