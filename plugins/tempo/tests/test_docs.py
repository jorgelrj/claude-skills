"""Tests for tempo_docs.py: status (drift between docs and code), ADR numbering and index, stamp, links.

Run: python3 -m unittest discover -s <plugin>/tests -p test_docs.py -v
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "docs" / "scripts" / "tempo_docs.py"
TEMPLATES = SCRIPT.parents[1] / "templates"


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout

    def write(self, path, text):
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def commit(self, msg, *paths):
        self.git("add", "-A", *paths) if paths else self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD").strip()

    def run_docs(self, *args, code=0):
        r = subprocess.run([sys.executable, str(SCRIPT), *args, "--repo", str(self.repo)],
                           capture_output=True, text=True)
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


class Adr(Repo):
    def test_next_default_width_and_consecutive(self):
        out = self.lines("adr", "next", "--title", "Use Postgres", "--title", "Café & REST: v2!")
        adr = (self.repo / "docs" / "adr").resolve()
        self.assertEqual(out, [f"ADR: {adr}/0001-use-postgres.md NUMBER 0001",
                               f"ADR: {adr}/0002-cafe-rest-v2.md NUMBER 0002"])
        self.assertFalse((self.repo / "docs").exists())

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

    def test_list_empty(self):
        self.assertEqual(self.lines("adr", "list"), ["ADR-LIST: 0"])

    def test_index_creates_and_is_idempotent(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A | pipe\nStatus: Accepted\n")
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Superseded by ADR-0003\n")
        out = self.lines("adr", "index")
        idx = (self.repo / "docs/adr/index.md").resolve()
        self.assertEqual(out, [f"ADR-INDEX: {idx} 2"])
        first = idx.read_text()
        self.assertIn("| [0001](0001-a.md) | A \\| pipe | Accepted |", first)
        self.assertIn("| [0002](0002-b.md) | B | Superseded by ADR-0003 |", first)
        self.lines("adr", "index")
        self.assertEqual(idx.read_text(), first)
        self.assertEqual(first.count("<!-- tempo-docs:adr-index -->"), 1)

    def test_index_keeps_text_around_markers_and_adds_new_rows(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.write("docs/adr/index.md", "# Decisions\n\nIntro.\n\n<!-- tempo-docs:adr-index -->\nold\n"
                                        "<!-- /tempo-docs:adr-index -->\n\nFooter.\n")
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Accepted\n")
        self.lines("adr", "index")
        text = (self.repo / "docs/adr/index.md").read_text()
        self.assertTrue(text.startswith("# Decisions\n\nIntro.\n\n<!-- tempo-docs:adr-index -->\n| ADR |"))
        self.assertTrue(text.endswith("<!-- /tempo-docs:adr-index -->\n\nFooter.\n"))
        self.assertNotIn("old", text)
        self.assertIn("[0002](0002-b.md)", text)

    def test_index_appends_markers_to_a_foreign_index(self):
        self.write("docs/adr/index.md", "# Our ADRs\n")
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        self.lines("adr", "index")
        text = (self.repo / "docs/adr/index.md").read_text()
        self.assertTrue(text.startswith("# Our ADRs\n\n<!-- tempo-docs:adr-index -->"))

    def test_index_check_writes_nothing(self):
        self.write("docs/adr/0001-a.md", "# ADR-0001: A\nStatus: Accepted\n")
        idx = (self.repo / "docs/adr/index.md").resolve()
        self.assertEqual(self.lines("adr", "index", "--check"), [f"ADR-INDEX: {idx} 1 OUTDATED"])
        self.assertFalse(idx.exists())
        self.lines("adr", "index")
        self.assertEqual(self.lines("adr", "index", "--check"), [f"ADR-INDEX: {idx} 1 CURRENT"])
        self.write("docs/adr/0002-b.md", "# ADR-0002: B\nStatus: Accepted\n")
        before = idx.read_text()
        self.assertEqual(self.lines("adr", "index", "--check"), [f"ADR-INDEX: {idx} 2 OUTDATED"])
        self.assertEqual(idx.read_text(), before)

    def test_index_check_on_missing_folder_creates_nothing(self):
        out = self.lines("adr", "index", "--check", "--adr", "nowhere")
        self.assertTrue(out[0].endswith("nowhere/index.md 0 OUTDATED"))
        self.assertFalse((self.repo / "nowhere").exists())

    def test_index_on_empty_folder(self):
        out = self.lines("adr", "index", "--adr", "decisions")
        self.assertTrue(out[0].endswith("decisions/index.md 0"))
        self.assertTrue((self.repo / "decisions/index.md").exists())


class Stamp(Repo):
    def test_insert_then_replace(self):
        self.write("docs/index.md", "# Docs\n\ntext\n\n\n")
        first = self.commit("one")
        out = self.lines("stamp")
        self.assertEqual(out[0].split()[1], first[:12])
        text = (self.repo / "docs/index.md").read_text()
        self.assertRegex(text, r"^# Docs\n\ntext\n\n<!-- tempo-docs: refreshed [0-9a-f]{12} \d{4}-\d{2}-\d{2} -->\n$")
        second = self.commit("two")
        self.lines("stamp")
        text = (self.repo / "docs/index.md").read_text()
        self.assertEqual(text.count("tempo-docs: refreshed"), 1)
        self.assertIn(second[:12], text)
        self.assertTrue(text.rstrip("\n").endswith("-->"))

    def test_explicit_sha(self):
        self.write("docs/index.md", "# Docs\n<!-- tempo-docs: refreshed abcdefabcdef 2020-01-01 -->\nmore\n")
        first = self.commit("one")
        self.commit("two")
        out = self.lines("stamp", "--sha", first)
        self.assertTrue(out[0].startswith(f"STAMP: {first[:12]} "))
        text = (self.repo / "docs/index.md").read_text()
        self.assertNotIn("abcdefabcdef", text)
        self.assertTrue(text.startswith("# Docs\nmore\n\n<!-- tempo-docs"))

    def test_missing_index_fails(self):
        self.commit("one")
        r = subprocess.run([sys.executable, str(SCRIPT), "stamp", "--repo", str(self.repo)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("ERROR:", r.stderr)

    def test_bad_sha_fails(self):
        self.write("docs/index.md", "# Docs\n")
        self.commit("one")
        self.run_docs("stamp", "--sha", "nope", code=2)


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
        (self.repo / "docs/index.md").write_text("# D\n[ok](a.md)\n")
        self.assertEqual(self.lines("links"), ["LINKS: OK"])

    def test_usage_error_exits_2(self):
        r = subprocess.run([sys.executable, str(SCRIPT), "adr", "next"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class Templates(unittest.TestCase):
    def test_every_layout_doc_has_a_template(self):
        names = {"index", "charter", "architecture", "conventions", "domain", "api", "design-system", "workflow",
                 "troubleshooting", "challenges", "adr", "adr-index"}
        for n in names:
            self.assertTrue((TEMPLATES / f"{n}.md").is_file(), n)
        for n in ("index", "personas", "journeys", "features", "strategy"):
            self.assertTrue((TEMPLATES / "product" / f"{n}.md").is_file(), n)

    def test_adr_template_matches_the_format(self):
        text = (TEMPLATES / "adr.md").read_text()
        self.assertTrue(text.startswith("# ADR-"))
        self.assertIn("Status: ", text)
        for h in ("Context", "Decision", "Rationale", "Consequences", "Alternatives considered"):
            self.assertIn(f"\n## {h}\n", text)
        self.assertIn("<!-- tempo-docs:adr-index -->", (TEMPLATES / "adr-index.md").read_text())

    def test_no_template_carries_a_stamp(self):
        for p in TEMPLATES.rglob("*.md"):
            self.assertNotRegex(p.read_text(), r"tempo-docs: refreshed [0-9a-f]", p.name)


if __name__ == "__main__":
    unittest.main()
