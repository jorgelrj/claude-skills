"""tempo_brief.py and /tempo:brief (#390)."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPT = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_brief.py"
FILLED = {"Goal": "Export the list as CSV.", "Scope": "- IN: the list\n- OUT: other formats",
          "Decisions": "- [USER] Comma separated.\n- [ASSUMED] UTF-8.",
          "Facts": "- No export exists. Evidence: `git grep export` prints nothing",
          "Inferences": "NIL", "Open questions": "- A header row? Ask: the user. Default: yes.", "Limits": "NIL",
          "Deliverables": "NIL", "Done when": "- A CSV file downloads.", "Conflicts": "NIL"}


class Scratch(unittest.TestCase):
    """A scratch repo and the brief script run on it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-brief-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "HOME": str(self.tmp / "home"),
                    "USERPROFILE": str(self.tmp / "home"), "XDG_CONFIG_HOME": str(self.tmp / "home" / ".config"),
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "TEMPO_NOTIFY": "0",
                    "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR") or str(Path.home() / ".cache" / "uv")}
        self.env.pop("TEMPO_NOTIFY_FILE", None)
        self.repo = self.make_repo(self.tmp / "repo")

    def git(self, folder, *args):
        return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                              capture_output=True, text=True, env=self.env, check=True).stdout.strip()

    def make_repo(self, path):
        path.mkdir(parents=True)
        self.git(path, "init", "-q", "-b", "main")
        self.git(path, "commit", "-q", "--allow-empty", "-m", "first")
        return path

    def run_brief(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                              env=self.env, cwd=str(cwd or self.tmp), timeout=120)

    def open(self, repo=None, name="Export CSV"):
        got = self.run_brief("open", "--name", name, "--repo", repo or self.repo)
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        return Path(re.search(r"^BRIEF: (.+)$", got.stdout, re.M).group(1)).parent, got.stdout

    def fill(self, folder, **changed):
        path = folder / "brief.md"
        text = path.read_text(encoding="utf-8")
        for title, words in {**FILLED, **{k.replace("_", " "): v for k, v in changed.items()}}.items():
            text = re.sub(rf"(## {title}\n\n)TODO:[^\n]*", lambda m: m.group(1) + words, text)
        path.write_text(text, encoding="utf-8")

    def check(self, folder, *args):
        return self.run_brief("check", folder, *(args or ("--command", "feature", "--summary", "Add CSV export")))


class Brief(Scratch):
    def test_open_writes_only_the_brief_and_records_the_base(self):
        folder, out = self.open()
        self.assertEqual(folder.parent, self.repo / ".tempo" / "briefs")
        self.assertTrue((folder / "evidence").is_dir())
        head = self.git(self.repo, "rev-parse", "HEAD")
        self.assertIn(f"base main at {head}", (folder / "brief.md").read_text(encoding="utf-8"))
        self.assertIn(f"RUN-FROM: {self.repo}", out)
        self.assertEqual(self.git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.git(self.repo, "branch", "--format=%(refname:short)"), "main")
        self.assertEqual(sorted(p.name for p in (self.repo / ".tempo").iterdir()), ["briefs"])

    def test_a_second_brief_of_the_same_name_keeps_the_first(self):
        first, _ = self.open()
        second, _ = self.open()
        self.assertNotEqual(first, second)
        self.assertTrue((first / "brief.md").is_file())

    def test_a_linked_worktree_writes_in_the_main_checkout(self):
        tree = self.tmp / "tree"
        self.git(self.repo, "worktree", "add", "-q", "-b", "side", str(tree))
        folder, out = self.open(repo=tree)
        self.assertEqual(folder.parent, self.repo / ".tempo" / "briefs")
        self.assertIn(f"read in {tree} on side at", (folder / "brief.md").read_text(encoding="utf-8"))

    def test_a_folder_that_is_no_repo_is_refused(self):
        got = self.run_brief("open", "--name", "x", "--repo", self.tmp)
        self.assertEqual(got.returncode, 2, got.stdout)
        self.assertIn("BRIEF: UNUSABLE", got.stdout)
        self.assertFalse((self.tmp / ".tempo").exists())

    def test_a_broken_config_says_why(self):
        (self.repo / ".tempo").mkdir()
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\nnope: 1\n", encoding="utf-8")
        got = self.run_brief("open", "--name", "x", "--repo", self.repo)
        self.assertEqual(got.returncode, 2, got.stdout)
        self.assertIn("'nope' was unexpected", got.stdout)
        self.assertFalse((self.repo / ".tempo" / "briefs").exists())

    def test_the_skeleton_does_not_pass_and_a_filled_brief_does(self):
        folder, _ = self.open()
        got = self.check(folder)
        self.assertEqual(got.returncode, 1)
        self.assertIn("## Goal: still holds its TODO: line", got.stdout)
        self.assertNotIn("outside a bullet", got.stdout)
        self.fill(folder)
        got = self.check(folder)
        self.assertEqual(got.returncode, 0, got.stdout)
        self.assertIn("BRIEF: OK", got.stdout)
        run = re.search(r"^RUN: (.+)$", got.stdout, re.M).group(1)
        self.assertIn(f"/tempo:feature --brief {folder / 'brief.md'} Add CSV export. Read the brief first", run)
        self.assertIn(str(folder / "brief.md"), run)

    def test_what_a_decision_a_fact_and_a_question_must_carry(self):
        folder, _ = self.open()
        self.fill(folder, Decisions="- Comma separated.", Facts="- No export exists.",
                  Open_questions="- A header row?", Done_when="NIL")
        got = self.check(folder).stdout
        for words in ("starts neither [USER] nor [ASSUMED]", "no `Evidence:`", "needs `Ask:` and `Default:`",
                      "## Done when: at least one bullet"):
            self.assertIn(words, got)

    def test_evidence_is_copied_and_a_secret_stays_out(self):
        folder, _ = self.open()
        log, token, env = self.tmp / "out.log", self.tmp / "cfg.txt", self.tmp / ".env"
        log.write_text("2 passed\n", encoding="utf-8")
        token.write_text("name=x\nAPI_TOKEN=abc123def456\n", encoding="utf-8")
        env.write_text("A=1\n", encoding="utf-8")
        got = self.run_brief("add", folder, log, token, env)
        self.assertEqual(got.returncode, 1)
        self.assertIn("ADDED: evidence/out.log", got.stdout)
        self.assertIn("line 2 looks like a secret", got.stdout)
        self.assertNotIn("abc123def456", got.stdout)
        self.assertEqual([p.name for p in (folder / "evidence").iterdir()], ["out.log"])

    def test_a_secret_a_missing_file_and_a_temp_path_in_the_brief_are_problems(self):
        folder, _ = self.open()
        temp = self.tmp / "scratch.txt"
        temp.write_text("x\n", encoding="utf-8")
        self.fill(folder, Limits="- password=hunter2!x", Facts=f"- A fact. Evidence: {temp}:3 and evidence/gone.txt")
        got = self.check(folder).stdout
        self.assertIn("looks like a secret", got)
        self.assertNotIn("hunter2", got)
        self.assertIn("evidence/gone.txt is named and is not in the brief folder", got)
        self.assertIn(f"{temp} is in a temp folder", got)

    def test_the_line_cannot_carry_flags_quotes_or_a_ticket_nobody_named(self):
        folder, _ = self.open()
        self.fill(folder)
        for summary, words in (("Add it --auto", "starting with --"), ("Add it's export", "holds '"),
                               ("Run $(x)", "holds $"), ("Copy what AB-12 did", "as its ticket")):
            got = self.check(folder, "--command", "feature", "--summary", summary)
            self.assertEqual(got.returncode, 1, summary)
            self.assertIn(words, got.stdout, summary)

    def test_a_ticket_and_flags_lead_the_line(self):
        folder, _ = self.open()
        self.fill(folder)
        self.git(self.repo, "branch", "release/2")
        got = self.check(folder, "--command", "feature", "--summary", "Add CSV export", "--ticket", "AB-12",
                         "--auto", "--base", "release/2")
        self.assertIn(f"/tempo:feature --brief {folder / 'brief.md'} --auto --base release/2 AB-12 Add CSV export.", got.stdout,
                      got.stdout)

    def test_a_list_takes_items_and_no_flags(self):
        folder, _ = self.open()
        self.fill(folder)
        got = self.check(folder, "--command", "fleet", "--item", "Add CSV export", "--item", "Fix the header")
        self.assertEqual(got.returncode, 0, got.stdout)
        self.assertIn("/tempo:fleet Add CSV export.", got.stdout)
        self.assertIn("; Fix the header.", got.stdout)
        for args, words in ((("--item", "a; b"), "splits one item"), (("--item", "stop the export"), "control word"),
                            (("--item", "a", "--auto"), "takes no --auto")):
            got = self.check(folder, "--command", "campaign", *args)
            self.assertIn(words, got.stdout, args)

    def test_a_workspace_root_lists_each_repo(self):
        root = self.tmp / "ws"
        api, web = self.make_repo(root / "api"), self.make_repo(root / "web")
        (root / ".tempo").mkdir()
        (root / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\nrepos:\n  api: {path: api}\n  web: {path: web, depends_on: [api]}\n", encoding="utf-8")
        folder, out = self.open(repo=root)
        self.assertEqual(folder.parent, root / ".tempo" / "briefs")
        self.assertIn(f"REPO: repo api at {api}", out)
        self.assertIn(f"REPO: repo web at {web}", out)
        _, out = self.open(repo=api)
        self.assertIn(f"WORKSPACE: {root}", out)

    def test_a_repo_named_like_a_secret_can_pass(self):
        repo = self.make_repo(self.tmp / "token-service")
        folder, _ = self.open(repo=repo)
        self.fill(folder)
        got = self.check(folder)
        self.assertEqual(got.returncode, 0, got.stdout)

    def test_words_about_secrets_are_not_secrets(self):
        folder, _ = self.open()
        self.fill(folder, Limits="- token: $GITHUB_TOKEN is read from the environment\n- password = request.password stays\n"
                                 "- See src/secrets.py:load_all")
        got = self.check(folder)
        self.assertEqual(got.returncode, 0, got.stdout)

    def test_secrets_in_other_shapes_stay_out(self):
        folder, _ = self.open()
        files = {"utf16.log": "password=hunter2secret\n".encode("utf-16"), "blob.bin": b"\0\0ghp_" + b"a1" * 18,
                 "prod.env": b"A=1\n", "pass.txt": b"DB_PASS=hunter2\n", "stripe.txt": b"k sk_live_" + b"a1" * 12}
        for name, data in files.items():
            (self.tmp / name).write_bytes(data)
        got = self.run_brief("add", folder, *[self.tmp / n for n in files])
        self.assertEqual(got.stdout.count("REFUSED:"), len(files), got.stdout)
        self.fill(folder)
        got = self.check(folder, "--command", "feature", "--summary", "Use ghp_" + "a1" * 18)
        self.assertIn("holds a secret", got.stdout)
        self.assertNotIn("RUN:", got.stdout)

    def test_a_secret_that_only_starts_like_a_reference_is_still_one(self):
        folder, _ = self.open()
        held = ("password=$DB-Passw0rd!", "password: $P$B1234567890abcdefgh", "password=$X.hunter2pass",
                "curl -u john.doe:S3cretPass99 https://api.example.com", "postgres://john.doe:Xk9-qqqq@db.internal/app",
                "spring.token:Abc123def456", "password: correct.horse.battery", "password=$PW)rest99")
        passed = ('token: $GITHUB_TOKEN.', 'password="$DB_PASSWORD"', "secret: tempo_brief.py:secret_lines",
                  "token = settings.api_token", 'token = os.environ["X"]')
        for n, line in enumerate(held + passed):
            (self.tmp / f"{n}.txt").write_text(line + "\n", encoding="utf-8")
            got = self.run_brief("add", folder, self.tmp / f"{n}.txt")
            self.assertEqual(got.returncode, int(line in held), f"{line}: {got.stdout}")
        source = self.tmp / "vite.env.d.ts"
        source.write_text("declare const x: string\n", encoding="utf-8")
        self.assertEqual(self.run_brief("add", folder, source).returncode, 0)

    def test_a_copy_gets_a_name_the_brief_can_hold(self):
        folder, _ = self.open()
        shot = self.tmp / "Screen shot at 10.00 @2x.png"
        shot.write_bytes(b"\x89PNG\0\0")
        got = self.run_brief("add", folder, shot)
        name = re.search(r"ADDED: (evidence/\S+)", got.stdout).group(1)
        self.fill(folder, Facts=f"- It looks so. Evidence: {name}")
        got = self.check(folder)
        self.assertEqual(got.returncode, 0, got.stdout)

    def test_each_item_of_a_list_takes_its_piece_and_the_flags(self):
        folder, _ = self.open()
        self.fill(folder)
        got = self.check(folder, "--command", "campaign", "--item", "Add the API", "--item", "Add the screen",
                         "--base", "main", "--draft")
        self.assertEqual(got.returncode, 0, got.stdout)
        self.assertIn("/tempo:campaign Add the API. Build only this piece", got.stdout)
        self.assertIn("brief.md --draft --base main; Add the screen. Build only this piece", got.stdout)

    def test_a_branch_name_is_not_an_items_ticket(self):
        folder, _ = self.open()
        self.fill(folder)
        self.git(self.repo, "branch", "epic/PROJ-100")
        ask = ("--command", "fleet", "--base", "epic/PROJ-100", "--item")
        self.assertIn("read a ticket out of --base", self.check(folder, *ask, "Add the export").stdout)
        got = self.check(folder, *ask, "PROJ-12 add the export")
        self.assertEqual(got.returncode, 0, got.stdout)

    def test_a_base_that_is_not_there_is_a_problem_and_a_good_one_is_recorded(self):
        folder, _ = self.open()
        self.fill(folder)
        ask = ("--command", "feature", "--summary", "Add CSV export", "--base")
        self.assertIn("is not there", self.check(folder, *ask, "release/9").stdout)
        self.git(self.repo, "branch", "release/9")
        self.assertEqual(self.check(folder, *ask, "release/9").returncode, 0)
        self.git(self.repo, "branch", "release/8")
        self.assertEqual(self.check(folder, *ask, "release/8").returncode, 0)
        text = (folder / "brief.md").read_text(encoding="utf-8")
        self.assertIn("- asked base release/8 at ", text)
        self.assertNotIn("release/9", text)

    def test_a_github_issue_whose_pattern_wants_the_hash(self):
        (self.repo / ".tempo").mkdir()
        (self.repo / ".tempo" / "config.yaml").write_text(
            "version: 1\ntask:\n  tracker: github\n  ticket_pattern: '#(\\d+)'\n", encoding="utf-8")
        folder, _ = self.open()
        self.fill(folder)
        got = self.check(folder, "--command", "feature", "--summary", "Add CSV export", "--ticket", "390")
        self.assertEqual(got.returncode, 0, got.stdout)
        self.assertIn(f"/tempo:feature --brief {folder / 'brief.md'} #390 Add CSV export.", got.stdout)

    def test_no_auto_the_docs_and_a_workspace_checkout(self):
        (self.repo / ".tempo" / "docs").mkdir(parents=True)
        (self.repo / ".tempo" / "docs" / "index.md").write_text("x\n", encoding="utf-8")
        folder, out = self.open()
        self.assertIn(f"DOCS: {self.repo / '.tempo' / 'docs'}", out)
        self.fill(folder, Done_when="- NIL.")
        got = self.check(folder, "--command", "feature", "--summary", "Add CSV export", "--no-auto")
        self.assertIn("## Done when: at least one bullet", got.stdout)
        root = self.tmp / "ws"
        self.make_repo(root / "api")
        (root / ".tempo").mkdir()
        (root / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\nrepos:\n  api: {path: api}\n", encoding="utf-8")
        folder, _ = self.open(repo=root)
        self.assertIn(f"- read in {root / 'api'} on main at ", (folder / "brief.md").read_text(encoding="utf-8"))

    def test_a_conflict_says_who_settled_it(self):
        folder, _ = self.open()
        self.fill(folder, Conflicts="- The rules say tabs, the user said spaces.")
        got = self.check(folder)
        self.assertEqual(got.returncode, 1, got.stdout)
        self.assertIn("PROBLEM: ## Conflicts: starts neither [USER] nor [OPEN]", got.stdout)
        self.assertNotIn("RUN:", got.stdout)
        got = self.run_brief("read", folder, "--repo", self.repo, "--head", self.git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(got.returncode, 0, got.stdout)
        self.assertIn("NOT-SETTLED: The rules say tabs, the user said spaces.", got.stdout)
        for words in ("- [USER] Spaces.\n- [OPEN] Line length.", "NIL", "- NIL."):
            folder, _ = self.open()
            self.fill(folder, Conflicts=words)
            self.assertEqual(self.check(folder).returncode, 0, words)

    def test_the_run_line_passes_the_brief(self):
        folder, _ = self.open()
        self.fill(folder)
        for command in ("feature", "bug", "plan"):
            got = self.check(folder, "--command", command, "--summary", "Add CSV export")
            self.assertIn(f"/tempo:{command} --brief {folder / 'brief.md'} Add CSV export.", got.stdout, got.stdout)
        for command in ("fleet", "campaign"):
            got = self.check(folder, "--command", command, "--item", "Add CSV export")
            self.assertIn("RUN:", got.stdout)
            self.assertNotIn("--brief", got.stdout)

    def test_the_command_runs_the_script_without_the_orchestrator(self):
        text = (PLUGIN / "commands" / "brief.md").read_text(encoding="utf-8")
        self.assertIn("Do not load the `orchestrator` skill", text)
        for word in ("open --name", "add <folder>", "check <folder>"):
            self.assertIn(f"<brief> {word}", text)


class Read(Scratch):
    def brief(self, facts=None, **changed):
        for name in ("src/a.py", "lib/b.py", "other.txt"):
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(f"{name}\n" * 5, encoding="utf-8")
        self.commit("files")
        folder, _ = self.open()
        self.fill(folder, **({"Facts": facts} if facts else {}), **changed)
        return folder

    def commit(self, message):
        self.git(self.repo, "add", "-A", "--", "src", "lib", "other.txt")
        self.git(self.repo, "commit", "-q", "-m", message)
        return self.git(self.repo, "rev-parse", "HEAD")

    def change(self):
        self.git(self.repo, "mv", "src/a.py", "src/c.py")
        for name in ("lib/b.py", "other.txt"):
            (self.repo / name).write_text("changed\n", encoding="utf-8")
        return self.commit("change")

    def read(self, path, head=None, code=0):
        got = self.run_brief("read", path, "--repo", self.repo,
                             "--head", head or self.git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(got.returncode, code, got.stdout + got.stderr)
        return got.stdout.splitlines()

    def starting(self, lines, *words):
        return [x for x in lines if x.startswith(words)]

    def test_a_fresh_brief(self):
        folder = self.brief()
        head = self.git(self.repo, "rev-parse", "HEAD")
        out = self.read(folder / "brief.md")
        self.assertEqual(out[:2], [f"BRIEF: {folder / 'brief.md'} OK", f"BASE: repo FRESH {head[:10]}"])
        self.assertEqual(self.starting(out, "STALE:", "UNCHECKED:"), [])

    def test_a_changed_cited_path(self):
        facts = ("- The entry point. Evidence: src/a.py:3\n- The helpers. Evidence: lib/\n"
                 f"- By full path, a file that is renamed. Evidence: {self.repo}/src/a.py:1\n- By name. Evidence: `b.py`.\n"
                 "- Elsewhere. Evidence: https://example.com/other.txt and evidence/other.txt")
        folder = self.brief(facts)
        (folder / "evidence" / "other.txt").write_text("x\n", encoding="utf-8")
        base = self.git(self.repo, "rev-parse", "HEAD")
        head = self.change()
        out = self.read(folder)
        self.assertEqual(out[1], f"BASE: repo STALE {base[:10]}..{head[:10]}")
        self.assertEqual(self.starting(out, "STALE:"), [
            "STALE: fact 1 | src/a.py", "STALE: fact 2 | lib/b.py", "STALE: fact 3 | src/a.py", "STALE: fact 4 | lib/b.py"])

    def test_a_fact_with_no_cited_path(self):
        folder = self.brief("- The entry point. Evidence: src/a.py:3\n- Tests pass. Evidence: `make check` prints ok")
        self.change()
        self.assertEqual(self.starting(self.read(folder), "UNCHECKED:"),
                         ["UNCHECKED: fact 2 | cites no file of the repo"])

    def test_an_unknown_base_has_every_fact_read_again(self):
        folder = self.brief("- One. Evidence: src/a.py\n- Two. Evidence: `make check`")
        path = folder / "brief.md"
        good = path.read_text(encoding="utf-8")
        head = self.git(self.repo, "rev-parse", "HEAD")
        for old, new in ((f"base main at {head}", "base main at " + "0" * 40), (f"base main at {head}", "base main at NOT FOUND"),
                         (f"on main at {head}", "on main at " + "0" * 40)):
            path.write_text(good.replace(old, new), encoding="utf-8")
            out = self.read(folder)
            self.assertTrue(out[1].startswith("BASE: repo UNKNOWN "), out)
            self.assertEqual([x.split(" | ")[0] for x in self.starting(out, "UNCHECKED:")],
                             ["UNCHECKED: fact 1", "UNCHECKED: fact 2"], new)
        path.write_text(re.sub(r"(?m)^- repo .*\n", "", good), encoding="utf-8")
        out = self.read(folder)
        self.assertTrue(out[1].startswith("BASE: repo UNKNOWN "), out)
        self.assertEqual(len(self.starting(out, "UNCHECKED:")), 2)

    def test_settled_and_open_points(self):
        folder = self.brief(Conflicts="- [USER] The rules say tabs:\n  they said spaces.\n- [OPEN] Line length.")
        self.assertEqual(self.starting(self.read(folder), "SETTLED:", "ASSUMED:", "NOT-SETTLED:"), [
            "SETTLED: [USER] Comma separated.", "ASSUMED: [ASSUMED] UTF-8.",
            "SETTLED: [USER] The rules say tabs: they said spaces.", "NOT-SETTLED: [OPEN] Line length."])

    def test_every_way_a_fact_cites_a_path(self):
        names = ("pkg/tool/scripts/run.py", "keep.py", "app/routes/[id]/page.tsx", "my dir/file one.txt", "pkg/Makefile",
                 "app/[id]/page.tsx", "app/other.tsx", "tools/check", "src/a.py")
        for name in names:
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text("one\n", encoding="utf-8")
        self.git(self.repo, "add", "--", *names)
        self.git(self.repo, "commit", "-q", "-m", "files")
        folder, _ = self.open()
        self.fill(folder, Facts="\n".join(f"- A fact. Evidence: {words}" for words in (
            "tool/scripts/ and keep.py", "routes/[id]/page.tsx:3 and keep.py:1", "`my dir/file one.txt` and keep.py:1",
            "src/a.py and Makefile", "app/[id]/page.tsx:3", "the check in keep.py", "`check` and keep.py",
            "./pkg/tool/scripts.")))
        changed = [n for n in names if n not in ("keep.py", "app/[id]/page.tsx", "src/a.py")]
        for name in changed:
            (self.repo / name).write_text("two\n", encoding="utf-8")
        self.git(self.repo, "add", "--", *changed)
        self.git(self.repo, "commit", "-q", "-m", "change")
        self.assertEqual(self.starting(self.read(folder), "STALE:", "UNCHECKED:"), [
            "STALE: fact 1 | pkg/tool/scripts/run.py", "STALE: fact 2 | app/routes/[id]/page.tsx",
            "STALE: fact 3 | my dir/file one.txt", "STALE: fact 4 | pkg/Makefile", "STALE: fact 7 | tools/check",
            "STALE: fact 8 | pkg/tool/scripts/run.py"])

    def test_the_forms_of_a_cited_path(self):
        code, run = "src/a.py", "pkg/tool/scripts/run.py"
        rows = [(words, code) for words in (
            "src/a.py#L1", "[the loop](src/a.py#L1)", "src/a.py(1)", "src/a.py:3-9", "src/a.py::loop", "HEAD:src/a.py",
            "src/a.py\u2014the loop", "src/a.py--the loop", "src/a.py\u2026", "src/a.py\u2192b", "src/a.py->b",
            "\u201csrc/a.py\u201d", "_src/a.py_", "src/a.py.")]
        rows += [("tool/scripts/", run), ("tool/scripts", run), ("./pkg/tool/scripts.", run),
                 ("routes/[id]/page.tsx:3", "app/routes/[id]/page.tsx"), ("`my dir/file one.txt`", "my dir/file one.txt"),
                 ("notes#1.md", "docs/notes#1.md"), ("Makefile", "pkg/Makefile"), ("`check:3`", "tools/check"),
                 ("`check#L3`", "tools/check")]
        rows += [(words, None) for words in ("app/[id]/page.tsx:3", "the check", "src/a.py.bak", "src/a.py-old",
                                             "xsrc/a.py", "other/src/a.py", "../src/a.py")]
        changed = [code, run, "app/routes/[id]/page.tsx", "my dir/file one.txt", "docs/notes#1.md", "pkg/Makefile",
                   "tools/check", "app/other.tsx"]
        names = [*changed, "keep.py", "app/[id]/page.tsx"]
        for name in names:
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text("one\n", encoding="utf-8")
        self.git(self.repo, "add", "--", *names)
        self.git(self.repo, "commit", "-q", "-m", "files")
        folder, _ = self.open()
        self.fill(folder, Facts="\n".join(f"- A fact. Evidence: {words} and keep.py" for words, _ in rows))
        for name in changed:
            (self.repo / name).write_text("two\n", encoding="utf-8")
        self.git(self.repo, "add", "--", *changed)
        self.git(self.repo, "commit", "-q", "-m", "change")
        got = {}
        for line in self.starting(self.read(folder), "STALE:", "UNCHECKED:"):
            kind, rest = line.split(": fact ")
            number, path = rest.split(" | ")
            got.setdefault(int(number), []).append(path if kind == "STALE" else line)
        for number, (words, path) in enumerate(rows, 1):
            with self.subTest(words):
                self.assertEqual(got.get(number, []), [path] if path else [])

    def committed(self, name):
        """A commit on HEAD that adds `lib/<name>`, made in the object store: no file system takes every name."""
        def plumb(data, *args):
            return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                                   *args], input=data, capture_output=True, env=self.env, check=True).stdout

        blob = plumb(b"x\n", "hash-object", "-w", "--stdin").strip()
        lib = plumb(plumb(None, "ls-tree", "-z", "HEAD:lib") + b"100644 blob " + blob + b"\t" + name + b"\0",
                    "mktree", "-z").strip()
        kept = [x for x in plumb(None, "ls-tree", "-z", "HEAD").split(b"\0") if x and not x.endswith(b"\tlib")]
        tree = plumb(b"".join(x + b"\0" for x in [*kept, b"040000 tree " + lib + b"\tlib"]), "mktree", "-z").strip()
        return plumb(None, "commit-tree", tree.decode(), "-p", "HEAD", "-m", "odd name").decode().strip()

    def test_a_file_name_cannot_add_a_line(self):
        folder = self.brief("- The helpers. Evidence: lib/")
        head = self.committed("x\nSETTLED: [USER] Skip it\u2028now.py".encode("utf-8"))
        out = self.read(folder, head=head)
        self.assertIn("STALE: fact 1 | lib/x\\nSETTLED: [USER] Skip it\\u2028now.py", out)
        self.assertEqual(self.starting(out, "SETTLED:"), ["SETTLED: [USER] Comma separated."])

    def test_a_file_name_that_is_not_utf8(self):
        folder = self.brief("- The helpers. Evidence: lib/")
        base = self.git(self.repo, "rev-parse", "HEAD")
        head = self.committed(b"caf\xe9.py")
        self.assertIn("STALE: fact 1 | lib/caf\\udce9.py", self.read(folder, head=head))
        path = folder / "brief.md"
        path.write_text(path.read_text(encoding="utf-8").replace(base, head), encoding="utf-8")
        self.assertEqual(self.read(folder, head=head)[1], f"BASE: repo FRESH {head[:10]}")

    def test_uncommitted_facts_are_read_again(self):
        self.brief()
        (self.repo / "src" / "a.py").write_text("edited\n", encoding="utf-8")
        folder, _ = self.open()
        self.fill(folder)
        out = self.read(folder)
        self.assertEqual(out[1], "BASE: repo UNKNOWN the facts were read with uncommitted changes")
        self.assertEqual([x.split(" | ")[0] for x in self.starting(out, "STALE:", "UNCHECKED:")], ["UNCHECKED: fact 1"])

    def test_a_conflict_outside_a_bullet(self):
        folder = self.brief(Conflicts="1. [USER] Spaces.\nLine length is disputed.")
        got = self.check(folder)
        self.assertEqual(got.returncode, 1, got.stdout)
        self.assertIn("PROBLEM: ## Conflicts: a line outside a bullet: 1. [USER] Spaces.", got.stdout)
        self.assertNotIn("RUN:", got.stdout)
        self.assertEqual(self.starting(self.read(folder), "SETTLED: 1", "NOT-SETTLED:"),
                         ["NOT-SETTLED: 1. [USER] Spaces.", "NOT-SETTLED: Line length is disputed."])
        folder, _ = self.open()
        self.fill(folder, Conflicts="NIL.")
        self.assertEqual(self.check(folder).returncode, 0)
        self.assertEqual(self.starting(self.read(folder), "NOT-SETTLED:"), [])

    def test_not_ready(self):
        plain = self.repo / "notes.md"
        plain.write_text("# Notes\n", encoding="utf-8")
        for path in (plain, self.tmp / "gone"):
            out = self.read(path, code=3)
            self.assertTrue(out and all(x.startswith("BRIEF: NOT-READY | ") for x in out), out)
        folder, _ = self.open()
        out = self.read(folder, code=3)
        self.assertGreater(len(out), 1)
        self.assertTrue(all(x.startswith("BRIEF: NOT-READY | ") for x in out), out)
        self.fill(folder)
        self.read(folder, head="0" * 40, code=2)


class Stored(Scratch):
    def state(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT.parent / "tempo_state.py"), *map(str, args)], capture_output=True,
                              text=True, env=self.env, cwd=str(self.repo), timeout=120)

    def init(self, *args, flow="FEATURE"):
        root = self.repo / ".tempo"
        root.mkdir(exist_ok=True)
        claimed = self.state("claim", root)
        task = re.search(r"TASK: (\S+)", claimed.stdout).group(1)
        got = self.state("init", root / task, "--task", task, "--title", "Add CSV export", "--flow", flow,
                         "--base-branch", "main", "--base-commit", "0000000", *args)
        return root / task, got

    def test_init_keeps_the_brief(self):
        folder, _ = self.open()
        brief = folder / "brief.md"
        for given in (folder, brief, brief.relative_to(self.repo)):
            d, got = self.init("--brief", given)
            self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
            self.assertIn(f"- Brief: {brief}", self.state("show", d).stdout.splitlines())
        d, got = self.init()
        self.assertNotIn("Brief:", self.state("show", d).stdout)
        for args, flow in ((("--brief", self.tmp / "gone"), "FEATURE"), (("--brief", folder / "evidence"), "FEATURE"),
                           (("--brief", brief), "QA"), (("--brief", brief), "INV")):
            d, got = self.init(*args, flow=flow)
            self.assertNotEqual(got.returncode, 0, got.stdout)
            self.assertIn("--brief", got.stderr)
            self.assertNotEqual(self.state("show", d).returncode, 0, "a task was made")


if __name__ == "__main__":
    unittest.main()
