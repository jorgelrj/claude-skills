"""Tests for `tempo_docs.py deliver`: a docs delivery lands verbatim, or the doc goes to a builder untouched."""
import json
import sys

import test_docs

BLOCK = "FILE: {doc}\nANCHOR: {anchor}\nREPLACE-WITH:\n{text}\nWHY: the diff\n"


class Deliver(test_docs.Repo):
    def setUp(self):
        super().setUp()
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.test")
        self.write(".gitignore", ".tempo/\n")
        self.write("src/a.py", "1\n")
        for name in ("one", "two"):
            self.write(f"docs/{name}.md", f"# {name}\n\nPort is 1 (`src/a.py`).\nSame.\nSame.\n")
        self.write("docs/index.md", "# Docs\n\n- [one](one.md)\n- [two](two.md)\n")
        self.write("docs/adr/0001-x.md", "# ADR-0001: x\n\nPort is 1.\n")
        self.commit("base")
        self.run_docs("stamp")
        self.commit("stamp")
        self.write("src/a.py", "2\n")
        self.head = self.commit("code")
        self.bars("BARS: NONE  WHY: docs only")

    def bars(self, line):
        (self.tmp / "bars.py").write_text(f"print({line!r})\n")

    def check(self, name, doc, *edits, extra=""):
        p = self.tmp / f"{name}.md"
        body = "\n".join(BLOCK.format(doc=doc, anchor=x, text=t) for x, t in edits) or "DOCS: no updates required. Internal.\n"
        p.write_text(f"DOC: {doc}\n{body}{extra}")
        return str(p)

    def deliver(self, *files, code=0, extra=()):
        return self.run_docs("deliver", *[x for f in files for x in ("--apply", f)], "--bars", f"{sys.executable} {self.tmp / 'bars.py'}",
                             "--message", "docs: the port", *extra, code=code)

    def test_tracked_edits_and_acks_are_committed(self):
        out = self.deliver(self.check("1", "docs/one.md", ("Port is 1 (`src/a.py`).", "Port is 2\n(`src/a.py`).")), self.check("2", "docs/two.md"))
        head = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(out, f"DELIVERED docs/one.md 1\nCONFIRMED docs/two.md\nDELIVER: OK 1 CONFIRMED 1 FALLBACK 0  HEAD: {head}\n")
        self.assertEqual(self.read("docs/one.md"), "# one\n\nPort is 2\n(`src/a.py`).\nSame.\nSame.\n")
        self.assertEqual(self.git("log", "--format=%s", f"{self.head}..HEAD"), "docs: confirm docs current\ndocs: the port\n")
        self.assertEqual(self.git("diff", "--name-only", f"{self.head}..HEAD").split(), ["docs/.acks.json", "docs/one.md"])
        self.assertIn("DOCS: OK", self.run_docs("status"))

    def test_what_it_cannot_place_is_left_whole_to_the_builder(self):
        ok = ("Port is 1 (`src/a.py`).", "x")
        for doc, edits, extra, why in (("docs/one.md", [ok, ("Same.", "y")], "", "on 2 lines"), ("docs/one.md", [ok, ("Gone", "y")], "", "not found"),
                                       ("docs/one.md", [("append to Ports", "y")], "", "append to"), ("docs/one.md", [ok, ok], "", "two proposals"),
                                       ("docs/adr/0001-x.md", [("Port is 1.", "y")], "", "an ADR"), ("docs/one.md", [ok], "MORE: 2\n", "more than 8")):
            before = self.read(doc)
            out = self.deliver(self.check("1", doc, *edits, extra=extra))
            self.assertIn(why, out)
            self.assertIn("DELIVER: OK 0 CONFIRMED 0 FALLBACK 1\n", out)
            self.assertEqual(self.read(doc), before)
            self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.head)

    def test_a_change_with_code_in_it_or_a_dirty_tree_changes_nothing(self):
        f = self.check("1", "docs/one.md", ("Port is 1 (`src/a.py`).", "x"))
        self.bars("BARS: NARROW  WHY: routine change")
        self.deliver(f, code=2)
        self.bars("BARS: NONE  WHY: x")
        self.write("src/a.py", "someone's edit\n")
        self.deliver(f, code=2)
        self.assertIn("Port is 1", self.read("docs/one.md"))
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.head)

    def test_a_refused_commit_leaves_nothing_behind(self):
        hook = self.repo / ".git/hooks/commit-msg"
        hook.parent.mkdir(exist_ok=True)
        f = self.check("1", "docs/one.md", ("Port is 1 (`src/a.py`).", "x"))
        for refuse in ("exit 1", "! grep -q confirm $1"):
            hook.write_text(f"#!/bin/sh\n{refuse}\n")
            hook.chmod(0o755)
            self.deliver(f, code=2)
            self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.head)
            self.assertEqual(self.git("status", "--porcelain"), "")
        hook.unlink()
        self.assertIn("DELIVER: OK 1", self.deliver(f))

    def test_the_same_call_again_applies_nothing_twice(self):
        files = [self.check("1", "docs/one.md", ("Port is 1 (`src/a.py`).", "Port is 1 (`src/a.py`).\nAdded.")), self.check("2", "docs/two.md", ("Gone", "x"))]
        self.deliver(*files)
        head = self.git("rev-parse", "HEAD")
        out = self.deliver(*files)
        self.assertIn("ALREADY docs/one.md\nFALLBACK docs/two.md: anchor not found: Gone\nDELIVER: OK 0 CONFIRMED 0 FALLBACK 1", out)
        self.assertEqual(self.read("docs/one.md").count("Added."), 1)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)

    def test_an_untracked_doc_is_never_touched(self):
        self.write("docs/mine.md", "my notes\n")
        out = self.deliver(self.check("1", "docs/mine.md", ("my notes", "x")))
        self.assertIn("FALLBACK docs/mine.md: not a tracked file", out)
        self.assertEqual(self.read("docs/mine.md"), "my notes\n")

    def test_two_blocks_and_an_empty_one(self):
        self.deliver(self.check("1", "docs/one.md", ("# one", "# One"), ("Port is 1 (`src/a.py`).", "")))
        self.assertEqual(self.read("docs/one.md"), "# One\n\nSame.\nSame.\n")

    def test_crlf_is_kept(self):
        self.write_bytes("docs/one.md", b"# one\r\nold\r\nend\r\n")
        self.commit("crlf")
        self.deliver(self.check("1", "docs/one.md", ("old", "new\nlines")))
        self.assertEqual((self.repo / "docs/one.md").read_bytes(), b"# one\r\nnew\r\nlines\r\nend\r\n")

    def test_a_local_home_is_staged_and_never_committed(self):
        home, task = self.repo / ".tempo/docs", self.repo / ".tempo/T-1"
        for name in ("one", "two"):
            self.write(f".tempo/docs/{name}.md", f"# {name}\n\nPort is 1 (`src/a.py`).\n")
        task.mkdir()
        out = self.deliver(self.check("1", "one.md", ("Port is 1 (`src/a.py`).", "Port is 2 (`src/a.py`).")), self.check("2", "two.md"),
                           extra=("--home", str(home), "--task-dir", str(task)))
        self.assertIn("DELIVER: OK 1 CONFIRMED 1 FALLBACK 0\n", out)
        self.assertIn("Port is 2", (task / "docs/new/one.md").read_text())
        self.assertIn("Port is 1", (home / "one.md").read_text())
        self.assertEqual((task / "docs/acks.txt").read_text().split(), ["two.md"])
        self.assertIn("one.md", json.loads((task / "docs/stage.json").read_text())["docs"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.head)


