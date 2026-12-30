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


class Brief(unittest.TestCase):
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
        self.assertIn("/tempo:feature Add CSV export. Read the brief first", run)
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
        self.assertIn("/tempo:feature --auto --base release/2 AB-12 Add CSV export.", got.stdout, got.stdout)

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
        self.assertIn("/tempo:feature #390 Add CSV export.", got.stdout)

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

    def test_the_command_runs_the_script_without_the_orchestrator(self):
        text = (PLUGIN / "commands" / "brief.md").read_text(encoding="utf-8")
        self.assertIn("Do not load the `orchestrator` skill", text)
        for word in ("open --name", "add <folder>", "check <folder>"):
            self.assertIn(f"<brief> {word}", text)


if __name__ == "__main__":
    unittest.main()
