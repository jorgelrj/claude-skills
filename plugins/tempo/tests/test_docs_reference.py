"""Tests for the plugin's own docs: every command has a row in docs/commands.md, every agent and
skill a row in docs/internals.md, no row names one that is gone, local links and anchors resolve,
and the diagrams carry their accessible title and description and load nothing from outside.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import os
import re
import ast
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
REPO = PLUGIN.parents[1]
DOCS = PLUGIN / "docs"

LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")


def table_rows(path):
    """The first cell of every table row (header and separator rows dropped)."""
    cells = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or re.match(r"^\|[\s:|-]+\|$", line):
            continue
        cells.append(line.split("|")[1].strip())
    return cells


def slug(heading):
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"`", "", heading.strip().lower())
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(path):
    found = set()
    in_code = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_code = not in_code
        elif not in_code and re.match(r"^#{1,6} ", line):
            found.add(slug(line.lstrip("#")))
    return found


def links(path):
    text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)
    text = re.sub(r"`[^`\n]*`", "", text)
    for m in LINK.finditer(text):
        yield m.group(1)


def markdown_files(root):
    """Every .md file under root, without git internals, worktrees, caches or dependencies."""
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__")]
        yield from (Path(top) / f for f in files if f.endswith(".md"))


class ReferenceRowsTest(unittest.TestCase):
    def test_every_command_has_a_row(self):
        rows = table_rows(DOCS / "commands.md")
        named = {m.group(1) for c in rows for m in [re.match(r"^`/tempo:([a-z-]+)[ `]", c)] if m}
        commands = {p.stem for p in (PLUGIN / "commands").glob("*.md")}
        self.assertEqual(sorted(commands - named), [], "commands with no row in docs/commands.md")
        self.assertEqual(sorted(named - commands), [], "rows in docs/commands.md for commands that do not exist")

    def test_the_docs_give_the_security_review_the_scripts_reasons(self):
        """tempo_sensitive.py decides (review-rules 2.2), and a dependency or outside input alone is none of its codes."""
        plugin, said = Path(__file__).resolve().parents[1], []
        for p in (plugin / "README.md", *sorted((plugin / "docs").glob("*.md"))):
            said += re.findall(r"(?i)(?:plus security when|security review joins)[^.)]*", p.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(said), 3)
        for words in said:
            self.assertNotRegex(words, r"dependency|\binput\b|\bauth\b")

    def test_every_agent_and_skill_has_a_row(self):
        rows = set(table_rows(DOCS / "internals.md"))
        agents = {f"`agents/{p.name}`" for p in (PLUGIN / "agents").glob("*.md")}
        skills = {f"`skills/{p.parent.name}/SKILL.md`" for p in (PLUGIN / "skills").glob("*/SKILL.md")}
        self.assertEqual(sorted((agents | skills) - rows), [], "agents or skills with no row in docs/internals.md")
        listed = {r for r in rows if re.match(r"^`(agents/[^`]+\.md|skills/[^`]+/SKILL\.md)`$", r)}
        self.assertEqual(sorted(listed - agents - skills), [], "rows in docs/internals.md for files that do not exist")


class ModeRows(unittest.TestCase):
    """docs/internals.md names each Mode file in the row of its agent."""

    def test_each_mode_file_is_in_the_row_of_its_agent(self):
        text = (DOCS / "internals.md").read_text(encoding="utf-8")
        files = {p.name for p in (PLUGIN / "modes").glob("*.md")}
        for name in sorted(files):
            row = next((x for x in text.splitlines() if x.startswith(f"| `agents/{name.split('-')[0]}.md` |")), "")
            self.assertIn(f"`modes/{name}`", row, name)
        self.assertEqual(sorted(set(re.findall(r"modes/([a-z-]+\.md)", text)) - files), [],
                         "docs/internals.md names a Mode file that does not exist")


class Design(unittest.TestCase):
    """The figures of docs/tempo-engine-design.md are those of the files."""

    def setUp(self):
        self.text = (REPO / "docs" / "tempo-engine-design.md").read_text(encoding="utf-8")
        self.skill = (PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")

    def test_every_piece_is_built(self):
        line = self.text.splitlines()[2]
        self.assertIn("N22, N23, N24, N25 and `brief-source` are built", line)
        self.assertNotIn("is not", line.split("`docs/")[0])

    def test_the_size_of_the_skill_is_the_size_of_the_file(self):
        said = re.search(r"The skill is now ([\d,]+) characters", self.text)
        self.assertIsNotNone(said)
        self.assertEqual(int(said[1].replace(",", "")), len(self.skill))

    def test_each_part_of_the_skill_has_its_size(self):
        parts = {p.split("\n")[0]: len(p) for p in re.split(r"(?m)^(?=#{2,3} )", self.skill)}

        def size(*starts):
            return sum(n for head, n in parts.items() if head.startswith(starts))

        rows = {c[1].strip(): c[3].strip() for c in
                (x.split("|") for x in self.text.splitlines() if x.startswith("| ")) if len(c) == 5}
        for part, *heads in (("the preamble", "---"), ("section 0", "## 0 "), ("the start block", "## 1 "),
                             ("how to run the loop", "## The loop"), ("section 4:", "## 4 "), ("section 4.5", "### 4.5 "),
                             ("section 5", "## 5 "), ("section 8", "## 8 "), ("sections 6, 12", "## 6 ", "## 12 ", "## 13 ")):
            said = next((v for k, v in rows.items() if k.startswith(part)), None)
            self.assertIsNotNone(said, part)
            self.assertEqual(int(said.replace(",", "")), size(*heads), part)

    def test_the_replay_of_n25_has_its_totals(self):
        self.assertIn("### Result for N25", self.text)
        result = self.text.split("### Result for N25", 1)[1].split("\n## ", 1)[0]
        rows = [x.split("|")[1:-1] for x in result.splitlines() if re.match(r"\| [A-Z]", x) and "AGREES" not in x]
        self.assertEqual(len(rows), 12)
        self.assertEqual([sum(int(r[i]) for r in rows) for i in range(1, 5)], [1974, 0, 0, 3331])


class LinksTest(unittest.TestCase):
    def pages(self):
        return [PLUGIN / "README.md", PLUGIN / "CHANGELOG.md", *sorted(DOCS.glob("*.md"))]

    def test_local_links_and_anchors_resolve(self):
        broken = []
        for page in self.pages():
            for target in links(page):
                if re.match(r"^[a-z]+:", target):
                    continue
                path, _, anchor = target.partition("#")
                dest = (page.parent / path).resolve() if path else page
                if not dest.exists():
                    broken.append(f"{page.relative_to(PLUGIN)}: {target}")
                elif anchor and dest.suffix == ".md" and anchor not in anchors(dest):
                    broken.append(f"{page.relative_to(PLUGIN)}: {target} (no such heading)")
        self.assertEqual(broken, [])

    def test_no_link_into_a_readme_heading_that_is_gone(self):
        """A link anywhere in the repo to a README anchor must still find its heading."""
        broken = []
        for page in markdown_files(REPO):
            for target in links(page):
                path, _, anchor = target.partition("#")
                if not anchor or not path.endswith("README.md") or re.match(r"^[a-z]+:", path):
                    continue
                dest = (page.parent / path).resolve()
                if dest.exists() and anchor not in anchors(dest):
                    broken.append(f"{page.relative_to(REPO)}: {target}")
        self.assertEqual(broken, [])

    def test_slug(self):
        self.assertEqual(slug("One task, several PRs"), "one-task-several-prs")
        self.assertEqual(slug("Evidence on the PR"), "evidence-on-the-pr")
        self.assertEqual(slug("`/tempo:report` keeps data (0.42.3, #165)"), "temporeport-keeps-data-0423-165")


class DiagramsTest(unittest.TestCase):
    def test_each_diagram_is_accessible_and_self_contained(self):
        svgs = sorted((DOCS / "assets").glob("*.svg"))
        self.assertEqual([p.name for p in svgs], ["stages.svg", "workspace.svg"])
        for p in svgs:
            text = p.read_text(encoding="utf-8")
            self.assertRegex(text, r'<svg[^>]*role="img"', p.name)
            self.assertRegex(text, r'<svg[^>]*aria-labelledby="t d"', p.name)
            self.assertRegex(text, r'<title id="t">[^<]+</title>', p.name)
            self.assertRegex(text, r'<desc id="d">[^<]{40,}</desc>', p.name)
            self.assertNotRegex(text, r"<image|<script|@import|@font-face|url\((?!#)", p.name)
            outside = [u for u in re.findall(r"https?://[^\"' )]+", text) if u != "http://www.w3.org/2000/svg"]
            self.assertEqual(outside, [], p.name)

    def test_each_diagram_is_shown_somewhere(self):
        shown = " ".join(p.read_text(encoding="utf-8") for p in [PLUGIN / "README.md", *DOCS.glob("*.md")])
        for p in (DOCS / "assets").glob("*.svg"):
            self.assertIn(f"assets/{p.name}", shown, p.name)


class StoreDocsTest(unittest.TestCase):
    """The docs say what the store is, what the import does and deletes, and how to get the old files back."""

    def holds(self, path, *words):
        text = path.read_text(encoding="utf-8")
        for word in words:
            self.assertIn(word, text, f"{path.name}: {word}")

    def test_the_store_and_the_import_are_described(self):
        self.holds(PLUGIN / "README.md", "~/.tempo/tempo.db", "tempo.db.import-")
        self.holds(DOCS / "internals.md", "tempo.db", "tempo_db.py", "tempo_import.py", "tempo_python.py",
                   "state_seed.py", "lease")
        self.holds(DOCS / "safety.md", "tempo.db.import-", "tar -xzpf", "IMPORT WAITS:", "db import-files --dry-run",
                   "uv python install 3.12", "cloud")
        self.holds(DOCS / "commands.md", "db status", "db import-files", "--dry-run", "--skip", "db export",
                   "--partial", "db load", "db use", "db new")
        self.holds(DOCS / "install.md", "3.51.3", "db status", "uv python install 3.12", "TEMPO_CHECKOUT_STORE=1")

    def test_a_checkout_is_run_with_a_cache_of_its_own(self):
        for path in (REPO / "CLAUDE.md", REPO / "README.md", DOCS / "install.md"):
            self.holds(path, "TEMPO_CACHE=<scratch folder> claude --plugin-dir")

    def test_a_local_marketplace_is_said_to_be_refused_the_store(self):
        for path in (REPO / "README.md", DOCS / "install.md"):
            text = path.read_text(encoding="utf-8")
            said = next((p for p in (" ".join(x.split()) for x in text.split("\n\n"))
                         if "local marketplace" in p and "real records" in p), "")
            for word in ("checkout folder", "refused this machine's store", "TEMPO_CACHE=<scratch folder>",
                         "TEMPO_CHECKOUT_STORE=1", "unreleased code", "delete"):
                self.assertIn(word, said, f"{path.name}: {word}")
        self.assertNotIn("and reinstall", (DOCS / "install.md").read_text(encoding="utf-8"))
        self.holds(DOCS / "internals.md", "`orchestrator/scripts/tempo_stack.py`")

    def switching(self):
        return (DOCS / "safety.md").read_text(encoding="utf-8").split("### Switching from 0.53.1 or earlier", 1)[1]

    def in_order(self, text, *words):
        at = [text.find(w) for w in words]
        self.assertNotIn(-1, at, [w for w, i in zip(words, at) if i < 0])
        self.assertEqual(at, sorted(at), words)

    def store_release(self):
        """The changelog's entry of 0.54.0, the release that moved the state into the store."""
        return next(x for x in (PLUGIN / "CHANGELOG.md").read_text(encoding="utf-8").split("\n## ") if "(0.54.0)" in x.split("\n")[0])

    def test_the_old_version_is_stopped_before_the_update(self):
        self.in_order(self.switching().split("**Do this in order.**", 1)[1], "Finish or stop campaigns and fleets", "Close every session of the older",
                      "claude plugin update tempo@jorgelrj-skills", "db import-files --dry-run", "**If the update came first.**")
        self.in_order(self.store_release(), "finish or stop campaigns and fleets", "close every session of the older", "Then update",
                      "db import-files --dry-run")

    def test_the_way_back_warns_before_it_overwrites(self):
        back = self.switching().split("**There is no command to go back.**", 1)[1]
        self.in_order(back, "overwrites", "CONFLICT:", "tar -xzpf", "git clone --branch tempo-v0.53.1",
                      "claude plugin marketplace add")
        self.in_order(back, "each task folder that still holds state files", "To update again",
                      "claude plugin marketplace add jorgelrj/claude-skills")

    def test_the_plugin_folder_and_the_import_s_lines_are_said(self):
        self.holds(DOCS / "safety.md", "~/.claude/plugins/cache/jorgelrj-skills/tempo/<version>",
                   "records of task folders that are gone", "line of `events.jsonl`")
        row = next(x for x in (DOCS / "commands.md").read_text(encoding="utf-8").splitlines()
                   if x.startswith("| `<state> db import-files"))
        self.assertIn("`--dry-run` exits 0", row)

    def test_the_one_line_for_gone_folders_is_told_from_a_checkout_that_is_away(self):
        for name in ("safety.md", "commands.md"):
            self.holds(DOCS / name, "gone from a checkout that is there",
                       "A checkout or disk that is not there is named")
        skill = (PLUGIN / "skills" / "distill" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn(": To read the states", skill)

    def test_the_changelog_says_what_a_person_has_to_do(self):
        entry = self.store_release()
        for word in ("#273", "state.md", "db import-files --dry-run", "db import-files", "tempo.db.import-",
                     "uv python install 3.12", "no command to go back"):
            self.assertIn(word, entry)
        self.assertNotIn("Task state is still in the old files", entry)


class NoStateFileTest(unittest.TestCase):
    """Nobody writes state.json or state.md: what is printed or documented names the task's state."""

    def test_the_fleet_and_campaign_guides(self):
        for name, word in (("fleet.md", "state.json"), ("campaign.md", "state.json")):
            self.assertNotIn(word, (DOCS / name).read_text(encoding="utf-8"), name)

    def test_the_help_and_the_messages_of_the_scripts(self):
        for path in [*(PLUGIN / "skills").glob("*/scripts/*.py")]:
            if path.name in ("tempo_state.py", "tempo_import.py"):  # they say which old files are imported
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docs = {id(n.body[0].value) for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(n) is not None}
            said = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                    and id(n) not in docs and ("state.json" in n.value or "state.md" in n.value)]
            # a file the report's snapshot writes, and the old file the fleet names when one is there
            said = [x for x in said if x != "state.json" and x != "state.md"]
            self.assertEqual(said, [], path.name)


class ChangelogTest(unittest.TestCase):
    def test_unreleased_first_then_versions_newest_first(self):
        heads = [l[3:] for l in (PLUGIN / "CHANGELOG.md").read_text(encoding="utf-8").splitlines() if l.startswith("## ")]
        self.assertNotIn("Unreleased", heads[1:], "Unreleased is the first entry")
        versions = []
        for h in heads[1:] if heads[0] == "Unreleased" else heads:
            m = re.search(r"(\d+)\.(\d+)\.(\d+)", h)
            self.assertIsNotNone(m, h)
            versions.append(tuple(int(x) for x in m.groups()))
        self.assertEqual(versions, sorted(versions, reverse=True))

    def test_readme_holds_no_version_notes(self):
        text = (PLUGIN / "README.md").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^#+ .*\(\d+\.\d+\.\d+")
        self.assertLessEqual(len(text.splitlines()), 220)


if __name__ == "__main__":
    unittest.main()
