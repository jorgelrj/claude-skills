"""Tests for tempo_config.py: a config written for 0.21.0 still passes, gates.full_bars: verify, task.trackers,
run: final targets, tests.always and tests.slow, dupes and the space WARN, the ci tier, run: ci targets, the
machine override file, sync merged, the qa surfaces, docs.home (listed when active or set), docs.adr and docs.update,
worktree links kept out of commits and checked to resolve (with
the Windows junction and copy fallbacks run through fake uname, cmd and cygpath), distill.suggest_after, and the
scoped build and lint commands, the keys, record and machine commands /tempo:init uses, and tickets, the
listing /tempo:campaign reads (through a fake atl.py in the plugin cache and a fake gh).

Run: python3 -m unittest discover -s <plugin>/tests -v
The script needs PyYAML and jsonschema. It runs the way tempo_procs.py runs it: `uv run --quiet` when uv is
installed (uv brings both), else this Python, which then needs both installed. With neither, the class is
skipped and one line on stderr says so, so `OK (skipped=N)` cannot hide it.
Each test makes its own git repo in a temp folder.
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "skills" / "config"
STATE_DIR = CONFIG.parent / "orchestrator" / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(CONFIG / "scripts"))
import _inproc  # noqa: E402
try:
    import tempo_config as _TC  # noqa: E402
except ImportError:
    _TC = None


def _runner():
    """(command that runs tempo_config.py, None), or (None, why it cannot run here)."""
    if shutil.which("uv"):
        return ["uv", "run", "--quiet"], None
    try:
        import jsonschema, yaml  # noqa: F401
    except ImportError as e:
        return None, (f"the config tests did not run: uv is not installed and {e.name} cannot be imported "
                      "(install uv, or `pip install pyyaml jsonschema`)")
    return [sys.executable], None


RUN, SKIP = _runner()
if SKIP:
    print(f"tempo: {SKIP}", file=sys.stderr)

# A repo config as 0.21.0 accepted it: no gates block, one scoped advisory target and one with a whole command only.
OLD = """\
version: 1
commands:
  test: cd app && melos run test
  test_one: cd {package} && flutter test {tests}
  build: cd app && melos run analyze
  lint: cd app && dart format --output=none --set-exit-if-changed .
targets:
  - name: web
    command: cd app && melos run test:web:full
    scoped_command: cd {package} && flutter test --platform chrome {tests}
    advisory: true
    paths: [app/**]
  - name: e2e
    command: cd app && melos run e2e
    run: critical
    paths: [app/**]
git:
  base_branch: develop
  commit:
    message: "{type}({scope}): {summary} (#{ticket})"
pr:
  base: develop
  draft: false
worktree:
  link: [app/.fvm]
task:
  tracker: github
  ticket_pattern: "(?:#|/issues/)(\\\\d+)"
  standing_decisions:
    - "The full Chrome suite runs for a critical change only."
"""
WEB = "web\tcd app && flutter test --platform chrome test/foo_test.dart\tadvisory\n"


@unittest.skipIf(SKIP, SKIP)
class StateDb(unittest.TestCase):
    """The state.db block: where it may sit, what check refuses without printing it, and `state-db`."""

    DEFAULT = {"backend": "sqlite", "location": None, "password_env": None}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-config-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws = self.tmp / "ws"
        self.repo = self.ws / "app"
        (self.repo / ".tempo").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.shared = self.repo / ".tempo" / "config.yaml"
        self.local = self.repo / ".tempo" / "config.local.yaml"
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
                    "TEMPO_NOTIFY_FILE": str(self.tmp / "no-notify.yaml"),
                    "TEMPO_MACHINE_FILE": str(self.tmp / "machine" / "machine.json")}
        self.env.pop("TEMPO_TEST_STATE_VAR", None)

    def cfg(self, *args, code=0, repo=None):
        argv = ["--repo", str(repo or self.repo), *map(str, args)]
        if _TC is not None:
            r = _inproc.run_main(_TC.main, argv, env=self.env)
        else:
            r = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), *argv],
                               capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertNotIn("hunter2", r.stdout + r.stderr)
        return r.stdout

    def block(self, path, db):
        path.write_text(("version: 1\n" if path == self.shared else "") + f"state:\n  db: {db}\n")

    def state_db(self, repo=None):
        return json.loads(self.cfg("state-db", repo=repo))

    def workspace(self, defaults="{}", entry="{}"):
        f = self.ws / ".tempo" / "workspace.yaml"
        f.parent.mkdir(exist_ok=True)
        f.write_text(f"version: 1\nworkspace: {{name: w}}\ndefaults:\n  state:\n    db: {defaults}\n"
                     f"repos:\n  app:\n    path: app\n    state:\n      db: {entry}\n")
        return f

    def test_state_db_prints_the_defaults_with_no_file_and_opens_no_store(self):
        self.assertEqual(self.state_db(), self.DEFAULT)
        self.assertEqual(list(self.tmp.rglob("tempo.db*")), [])
        self.assertIn("state.db.location\tnull\tdefault", self.cfg("keys", "state"))

    def test_each_file_takes_the_block_and_the_later_one_wins(self):
        self.workspace("{location: /srv/tempo/ws.db}", "{password_env: TEMPO_DB_PASSWORD}")
        self.assertEqual(self.state_db(), {**self.DEFAULT, "location": "/srv/tempo/ws.db",
                                           "password_env": "TEMPO_DB_PASSWORD"})
        self.block(self.shared, "{backend: sqlite, location: ~/team/tempo.db}")
        self.assertEqual(self.state_db()["location"], "~/team/tempo.db")
        self.block(self.local, "{location: /data/mine.db, password_env: _P2}")
        self.assertEqual(self.state_db(), {**self.DEFAULT, "location": "/data/mine.db", "password_env": "_P2"})
        self.block(self.local, "{location: null, password_env: null}")
        self.assertEqual(self.state_db(), self.DEFAULT)
        self.assertIn("PASS: ", self.cfg("check"))

    def test_a_location_from_the_environment_or_the_repo_root_is_absolute(self):
        self.env["TEMPO_TEST_STATE_VAR"] = str(self.tmp / "data")
        for given in ("${env:TEMPO_TEST_STATE_VAR}/tempo.db", "${repo}/tempo.db"):
            self.block(self.local, f'{{location: "{given}"}}')
            self.assertIn("PASS: ", self.cfg("check"))
            self.assertTrue(Path(self.state_db()["location"]).is_absolute(), given)
        self.env["TEMPO_TEST_STATE_VAR"] = "postgres://u:hunter2@h/db"
        self.block(self.local, '{location: "${env:TEMPO_TEST_STATE_VAR}"}')
        self.assertIn("state.db.location", self.cfg("check", code=1))
        del self.env["TEMPO_TEST_STATE_VAR"]
        self.assertIn("TEMPO_TEST_STATE_VAR", self.cfg("check", code=1))

    def test_check_names_the_file_and_key_and_never_prints_the_value(self):
        cases = [("{backend: postgres}", "state.db.backend"),
                 ("{backend: null}", "state.db.backend"),
                 ("{location: tempo.db}", "state.db.location"),
                 ("{location: ./hunter2/tempo.db}", "state.db.location"),
                 ('{location: ""}', "state.db.location"),
                 ('{location: "~tempo.db"}', "state.db.location"),
                 ('{location: "~tempo/tempo.db"}', "state.db.location"),
                 ('{location: "postgres://u:hunter2@h/db"}', "state.db.location"),
                 ('{location: "/srv/u:hunter2@h/tempo.db"}', "state.db.location"),
                 ('{location: "~/u:hunter2@h"}', "state.db.location"),
                 ("{location: [hunter2]}", "state.db.location"),
                 ('{password_env: "hunter2 x"}', "state.db.password_env"),
                 ('{password_env: ""}', "state.db.password_env"),
                 ("{password_env: 2hunter2}", "state.db.password_env"),
                 ("{password: hunter2}", "state.db: unknown key(s): password"),
                 ('"postgres://u:hunter2@h/db"', "state.db: not of type 'object'")]
        for path in (self.shared, self.local):
            for db, key in cases:
                with self.subTest(file=path.name, db=db):
                    self.block(path, db)
                    out = self.cfg("check", code=1)
                    self.assertIn(f"{path}: {key}", out)
                    self.assertIn(f"{path}: {key}", self.cfg("check", path, code=1))
                    for cmd in ("state-db", "resolve", "keys"):
                        self.cfg(cmd, code=1)
                    path.unlink()

    def machine_names(self, location):
        f = self.tmp / "machine" / "machine.json"
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps({"state_db": {"backend": "sqlite", "location": str(location), "password_env": None}}))

    def warnings(self, *args):
        """The WARN lines of the command that name the db use command, from either stream."""
        r = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(self.repo), *args],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return [line for line in (r.stdout + r.stderr).splitlines() if line.startswith("WARN:") and "db use" in line]

    def test_a_different_location_warns(self):
        self.env["HOME"], self.env["USERPROFILE"] = str(self.tmp / "home"), str(self.tmp / "home")
        for name, args in (("UV_CACHE_DIR", ["cache", "dir"]), ("UV_PYTHON_INSTALL_DIR", ["python", "dir"])):
            if RUN[0] == "uv" and not self.env.get(name):
                self.env[name] = subprocess.run(["uv", *args], capture_output=True, text=True).stdout.strip()
        self.block(self.local, f"{{location: {self.tmp}/other/tempo.db}}")
        for cmd in ("resolve", "check"):
            with self.subTest(cmd):
                [line] = self.warnings(cmd)
                self.assertIn(f"{self.tmp}/other/tempo.db", line)
                self.assertIn(str(self.tmp / "home" / ".tempo" / "tempo.db"), line)
                self.assertIn(f"tempo_state.py db use --repo {self.repo}", line)
        self.assertEqual(self.warnings("state-db"), [])
        self.machine_names(self.tmp / "other" / "tempo.db")
        self.assertEqual(self.warnings("resolve") + self.warnings("check"), [])
        self.block(self.local, "{location: ~/.tempo/tempo.db}")
        self.assertEqual(len(self.warnings("resolve")), 1)
        self.machine_names("~/.tempo/tempo.db")
        self.assertEqual(self.warnings("resolve"), [])
        self.assertEqual(list(self.tmp.rglob("tempo.db*")), [])

    def test_the_move_command_on_windows(self):
        """The platform flag is replaced in a process that then runs `resolve`: the command is checked as text."""
        wrapper = self.tmp / "as_windows.py"
        wrapper.write_text(
            '# /// script\n# dependencies = ["pyyaml>=6", "jsonschema>=4.18"]\n# ///\n'
            "import sys\n"
            f"sys.path[:0] = [{str(STATE_DIR)!r}, {str(CONFIG / 'scripts')!r}]\n"
            "import tempo_os\nimport tempo_config\ntempo_os.WINDOWS = True\n"
            "sys.exit(tempo_config.main(sys.argv[1:]))\n", encoding="utf-8")
        self.block(self.local, f"{{location: {self.tmp}/other/tempo.db}}")
        r = subprocess.run([*RUN, str(wrapper), "--repo", str(self.repo), "resolve"], capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [line] = [line for line in r.stderr.splitlines() if line.startswith("WARN:") and "db use" in line]
        script = STATE_DIR / "tempo_state.py"
        self.assertIn(f"PowerShell: python '{script}' db use --repo '{self.repo}'", line)
        self.assertIn(f'cmd.exe: python "{script}" db use --repo "{self.repo}"', line)
        self.assertNotIn("python3", line)

    def test_no_location_gives_no_warning(self):
        self.machine_names(self.tmp / "other" / "tempo.db")
        self.assertEqual(self.warnings("resolve") + self.warnings("check"), [])
        self.block(self.local, "{location: null}")
        self.assertEqual(self.warnings("resolve") + self.warnings("check"), [])

    def test_check_names_the_workspace_block(self):
        bad = '{location: "postgres://u:hunter2@h/db"}'
        f = self.workspace(defaults=bad)
        self.assertIn(f"{f}: defaults.state.db.location", self.cfg("check", code=1))
        f = self.workspace(entry=bad)
        self.assertIn(f"{f}: repos.app.state.db.location", self.cfg("check", code=1))


@unittest.skipIf(SKIP, SKIP)
class StoreThroughState(unittest.TestCase):
    """tempo_config.py may run on an affected Python, so it reads and records a task through tempo_state.py."""

    def setUp(self):
        Config.setUp(self)

    write = lambda self, text: Config.write(self, text)

    def test_it_never_imports_the_store(self):
        source = (CONFIG / "scripts" / "tempo_config.py").read_text(encoding="utf-8")
        named = {name for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.Import, ast.ImportFrom))
                 for name in ([a.name for a in node.names] if isinstance(node, ast.Import) else [node.module])}
        self.assertEqual(named & {"tempo_state", "tempo_db", "sqlite3"}, set())

    def test_the_sync_of_a_task_whose_state_is_not_imported_hands_on_exit_4(self):
        d = self.repo / ".tempo" / "T-009"
        d.mkdir()
        (d / "state.json").write_text('{"task": "T-009", "flow": "BUG"}')
        out = Config.cfg(self, "sync", "start", "--text", "nothing here", "--task", d, code=4)
        self.assertRegex(out, r"^SYNC: OFF \(no ticket in the request\)\nNOT IMPORTED: .*db import-files\n$")
        self.assertTrue((d / "state.json").is_file())


@unittest.skipIf(SKIP, SKIP)
class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-config-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
                    "TEMPO_NOTIFY_FILE": str(self.tmp / "no-notify.yaml")}  # HOME stays: uv keeps its packages there
        for f in ("app/pubspec.yaml", "app/lib/foo.dart", "app/test/foo_test.dart", ".tempo/config.yaml"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("")
        (self.repo / ".gitignore").write_text(".fvm\n")  # OLD links app/.fvm, which a real repo ignores
        (self.repo / "app" / ".fvm").mkdir()  # and has: check warns about a link whose source is missing
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "add", "app"], check=True)  # targets reads the tracked files
        self.write(OLD)

    def write(self, text):
        (self.repo / ".tempo" / "config.yaml").write_text(text)

    def cfg(self, *args, code=0):
        argv = ["--repo", str(self.repo), *map(str, args)]
        if _TC is not None:
            r = _inproc.run_main(_TC.main, argv, env=self.env)
        else:
            r = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), *argv],
                               capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def test_a_0_21_0_config_passes_check(self):
        self.assertEqual(self.cfg("check"),
                         f"PASS: {CONFIG / 'defaults.yaml'}, {self.repo / '.tempo' / 'config.yaml'}\n")
        self.assertEqual(self.cfg("check", *sorted((CONFIG / "templates").glob("*.yaml"))), "PASS: 2 file(s)\n")
        for value in ("on_demand", "integrate", "verify"):
            self.write(OLD + f"gates:\n  full_bars: {value}\n")
            self.assertIn("PASS: ", self.cfg("check"))
        self.write(OLD + "gates:\n  full_bars: never\n")
        self.assertIn("gates.full_bars: 'never' is not one of", self.cfg("check", code=1))

    def test_merge_wait_minutes_defaults_to_10_and_takes_0_but_not_less(self):
        self.assertEqual(json.loads(self.cfg("resolve"))["config"]["limits"]["merge_wait_minutes"], 10)
        self.write(OLD + "limits:\n  merge_wait_minutes: 0\n")
        self.assertEqual(json.loads(self.cfg("resolve"))["config"]["limits"]["merge_wait_minutes"], 0)
        self.assertIn("PASS: ", self.cfg("check"))
        self.write(OLD + "limits:\n  merge_wait_minutes: -1\n")
        self.assertIn("limits.merge_wait_minutes", self.cfg("check", code=1))

    def test_campaign_keys_have_defaults_and_are_checked(self):
        cfg = json.loads(self.cfg("resolve"))["config"]["campaign"]
        self.assertEqual(cfg, {"delivery": "stack", "max_weight": 6, "lane_weight": {"S": 1, "M": 2, "L": 3}, "heavy_weight": 1,
                               "lane_hours": {"S": 0.75, "M": 2, "L": 4}, "retries": 1, "max_usd": None, "max_hours": None,
                               "poll_seconds": 60, "pr_poll_seconds": 120, "min_free_pct": 10, "swap_growth_mb": 512,
                               "max_swap_pct": 60, "critical_swap_pct": 100, "max_load": 2.0, "max_emulators": 1, "hold_max_minutes": 30,
                               "usage_max_pct": {"five_hour": 95, "seven_day": 95}, "usage_stale_minutes": 15,
                               "limit_max_waits": 3, "limit_pause_running": True})
        (self.repo / ".tempo" / "config.local.yaml").write_text("campaign:\n  max_weight: 4\n  lane_weight: {L: 4}\n  max_usd: 50\n"
                                                                "  usage_max_pct: 90\n")
        self.assertIn("PASS: ", self.cfg("check"))
        cfg = json.loads(self.cfg("resolve"))["config"]["campaign"]
        self.assertEqual((cfg["max_weight"], cfg["lane_weight"], cfg["max_usd"]), (4, {"S": 1, "M": 2, "L": 4}, 50))
        self.assertEqual(cfg["usage_max_pct"], 90)  # one number for both windows
        for bad, why in (("max_weight: 0", "campaign.max_weight"), ("lane_weight: {XL: 5}", "campaign.lane_weight"),
                         ("retries: 9", "campaign.retries"), ("poll_seconds: 1", "campaign.poll_seconds"), ("speed: 2", "speed"),
                         ("usage_max_pct: {five_hour: 101}", "campaign.usage_max_pct"),
                         ("usage_max_pct: {daily: 90}", "campaign.usage_max_pct"),
                         ("usage_stale_minutes: 0", "campaign.usage_stale_minutes"),
                         ("limit_pause_running: 1", "campaign.limit_pause_running"),
                         ("delivery: both", "campaign.delivery")):
            (self.repo / ".tempo" / "config.local.yaml").write_text(f"campaign:\n  {bad}\n")
            self.assertIn(why, self.cfg("check", code=1))
        (self.repo / ".tempo" / "config.local.yaml").unlink()
        ws = self.tmp / "ws"
        (ws / ".tempo").mkdir(parents=True)
        (ws / ".tempo" / "workspace.yaml").write_text("version: 1\nworkspace: {name: w}\ndefaults:\n  campaign: {max_weight: 9}\n"
                                                      "repos:\n  app: {path: app, campaign: {retries: 0}}\n")
        self.assertEqual(self.cfg("check", ws / ".tempo" / "workspace.yaml"), "PASS: 1 file(s)\n")
        keys = self.cfg("keys", "campaign")
        self.assertIn("campaign.hold_max_minutes\t30\tdefault", keys)

    def test_bars_are_full_under_on_demand_and_deferred_under_verify(self):
        lock = "app/pubspec.lock"
        for text in (OLD, OLD + "gates:\n  full_bars: on_demand\n"):  # the default did not change
            self.write(text)
            self.assertEqual(self.cfg("bars", "--critical", "--final"), "BARS: FULL  WHY: critical change\n")
            self.assertEqual(self.cfg("bars", "--critical"),
                             "BARS: NARROW  WHY: critical change; FULL runs at the final integrate (--final)\n")
            self.assertEqual(self.cfg("bars", "--paths", lock, "--final"), f"BARS: FULL  WHY: gates.full_paths matches {lock}\n")
            # a fix round passes --final while FULL never ran: its own diff decides, and a routine fix stays NARROW
            self.assertEqual(self.cfg("bars", "--paths", "app/lib/foo.dart", "--final"), "BARS: NARROW  WHY: routine change\n")
            self.assertEqual(self.cfg("bars", "--paths", "app/lib/foo.dart"), "BARS: NARROW  WHY: routine change\n")
        self.write(OLD + "gates:\n  full_bars: integrate\n")
        self.assertEqual(self.cfg("bars", "--final"), "BARS: FULL  WHY: gates.full_bars is integrate\n")
        self.assertEqual(self.cfg("bars"), "BARS: NARROW  WHY: gates.full_bars is integrate; FULL runs at the final integrate (--final)\n")
        self.write(OLD + "gates:\n  full_bars: verify\n")
        narrow = "BARS: NARROW  WHY: gates.full_bars is verify\n"
        self.assertEqual(self.cfg("bars", "--critical", "--paths", lock), narrow + "DEFERRED: critical change\n")
        self.assertEqual(self.cfg("bars", "--paths", lock), narrow + f"DEFERRED: gates.full_paths matches {lock}\n")
        self.assertEqual(self.cfg("bars", "--paths", "app/lib/foo.dart"), narrow)  # no whole suite was owed

    def test_targets_scoped_only_never_prints_a_whole_command(self):
        paths = ("--critical", "--paths", "app/lib/foo.dart")
        self.assertEqual(self.cfg("targets", *paths), WEB + "e2e\tcd app && melos run e2e\n")
        self.assertEqual(self.cfg("targets", *paths, "--scoped-only"), WEB + "e2e\t# DEFERRED whole suite\n")
        self.assertEqual(self.cfg("targets", "--critical", "--scoped-only"),
                         "web\t# DEFERRED whole suite\tadvisory\ne2e\t# DEFERRED whole suite\n")
        self.assertEqual(self.cfg("targets", "--paths", "app/lib/foo.dart", "--scoped-only"), "")  # both run: critical

    def test_verify_gate_defers_whole_suites_unless_verify_asks(self):
        self.write(OLD + "gates:\n  full_bars: verify\n")
        out = self.cfg("targets", "--critical", "--full", "--paths", "app/lib/foo.dart")
        self.assertNotIn("melos run", out)
        self.assertIn("# DEFERRED whole suite", out)
        self.assertIn("melos run", self.cfg("targets", "--critical", "--full", "--verify", "--paths", "app/lib/foo.dart"))

    def test_trackers_pick_the_ticket_named_first_and_sync_is_opt_in(self):
        self.assertEqual(self.cfg("ticket", "--text", "Fix #215 for POD-3"), "TICKET: 215\nTRACKER: github\n")  # 0.21.0 form
        self.assertEqual(self.cfg("ticket", "--text", "T-004 again"), "TICKET: NONE\n")
        self.write(OLD.split("task:")[0] + TRACKERS)
        self.assertEqual(self.cfg("check"), f"PASS: {CONFIG / 'defaults.yaml'}, {self.repo / '.tempo' / 'config.yaml'}\n")
        self.assertEqual(self.cfg("ticket", "--text", "POD-3: see #215"), "TICKET: POD-3\nTRACKER: jira\n")
        self.assertEqual(self.cfg("ticket", "--text", "#215, from POD-3"), "TICKET: 215\nTRACKER: github\n")
        self.assertEqual(self.cfg("sync", "pr", "--text", "POD-3"), "SYNC: OFF (jira POD-3: nothing set for pr)\n")
        self.assertEqual(self.cfg("sync", "start", "--text", "nothing here"), "SYNC: OFF (no ticket in the request)\n")
        self.assertIn("atlassian-multi is not installed", self.cfg("sync", "start", "--text", "POD-3"))  # CLAUDE_CONFIG_DIR is empty
        self.assertEqual(self.cfg("sync", "pr", "--text", "#215"),
                         "WARN: 215 not moved: sync.project names no GitHub Projects board\n")
        self.assertEqual(self.cfg("sync", "start", "--text", "POD-3", "--check"), "SYNC: DUE (jira POD-3: start)\n")  # #155
        self.assertEqual(self.cfg("sync", "pr", "--text", "POD-3", "--check"), "SYNC: OFF (jira POD-3: nothing set for pr)\n")
        out = self.cfg("sync", "start", "--text", "nothing here", "--task", self.repo / ".tempo" / "T-009")
        self.assertIn("SYNC: OFF (no ticket in the request)\nWARN: the start sync ran but was not recorded", out)  # no state.json
        self.write(OLD + TRACKERS.replace("task:\n", ""))
        self.assertIn("trackers replaces tracker and ticket_pattern", self.cfg("check", code=1))


    def test_ticket_key_reads_the_body_through_the_plugin_cache_without_atl_on_path(self):  # #164
        self.write(OLD.split("task:")[0] + TRACKERS)
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.2.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True)
        (d / "atl.py").write_text("import sys\nprint('BODY of', sys.argv[3], '|', ' '.join(sys.argv[1:3]))\n")
        self.env["PATH"] = os.pathsep.join(p for p in self.env["PATH"].split(os.pathsep) if not shutil.which("atl", path=p))
        self.assertIsNone(shutil.which("atl", path=self.env["PATH"]))  # a bare `atl` would fail here
        self.assertEqual(self.cfg("ticket", "POD-3"), "BODY of POD-3 | jira get\n")
        self.assertEqual(self.cfg("ticket", "--text", "POD-3: see #215"), "TICKET: POD-3\nTRACKER: jira\n")  # --text unchanged
        self.cfg("ticket", "nonsense words", code=1)

    def test_ticket_key_reads_a_jira_shaped_key_with_no_tracker_and_picks_the_newest_version(self):  # review of #168
        d = lambda v: self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / v / "skills" / "atlassian-multi" / "scripts"
        for v in ("0.10.0", "0.9.0"):
            d(v).mkdir(parents=True)
            (d(v) / "atl.py").write_text(f"print('v{v}')\n")
        os.utime(d("0.10.0") / "atl.py", (1, 1))  # 0.9.0 is newer by mtime, 0.10.0 by version
        self.assertEqual(self.cfg("ticket", "AV-1"), "v0.10.0\n")  # the default config: tracker none
        self.assertEqual(self.cfg("ticket", "--text", "AV-1"), "TICKET: NONE\n")

    def test_ticket_key_of_another_configured_tracker_is_not_sent_to_jira(self):  # re-review of #168
        self.write(OLD.split("task:")[0] + "task:\n  trackers:\n    - type: linear\n      ticket_pattern: \"\\\\b(ENG-\\\\d+)\\\\b\"\n")
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.2.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True)
        (d / "atl.py").write_text("print('JIRA')\n")
        out = self.cfg("ticket", "ENG-12", code=1)
        self.assertIn("TICKET-READ: FAILED no reader for tracker type linear", out)
        self.assertNotIn("JIRA", out)

    def test_ticket_key_fails_loudly_when_the_plugin_is_missing_or_errors(self):  # #164
        self.write(OLD.split("task:")[0] + TRACKERS)
        out = self.cfg("ticket", "POD-3", code=2)  # CLAUDE_CONFIG_DIR is empty
        self.assertIn("TICKET-READ: FAILED POD-3: atlassian-multi is not installed", out)
        self.assertIn("atl init", out)
        self.assertIn("without flagging", out)
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.2.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True)
        (d / "atl.py").write_text("import sys\nsys.exit('atl: no account named')\n")
        out = self.cfg("ticket", "POD-3", code=2)
        self.assertIn("TICKET-READ: FAILED POD-3: atl: no account named", out)
        self.assertIn("atl doctor", out)

    def test_triage_and_orchestrator_never_skip_a_ticket_body_silently(self):  # #164
        root = CONFIG.parent.parent
        triage = (root / "agents" / "triage.md").read_text()
        orch = (root / "skills" / "orchestrator" / "SKILL.md").read_text()
        for text in (triage, orch):
            self.assertIn("ticket <KEY>", text)
            self.assertIn("TICKET-READ: FAILED", text)
        self.assertIn("never a bare `atl`", triage)

    def test_final_targets_print_with_final_critical_or_full_only(self):
        self.write(OLD.replace("    run: critical\n", "    run: final\n"))  # e2e becomes final; web keeps the advisory default
        e2e = "e2e\tcd app && melos run e2e\n"
        self.assertEqual(self.cfg("targets", "--paths", "app/lib/foo.dart"), "")
        self.assertEqual(self.cfg("targets", "--paths", "app/lib/foo.dart", "--final"), e2e)  # advisory stays critical-only
        self.assertEqual(self.cfg("targets", "--paths", "app/lib/foo.dart", "--critical"), WEB + e2e)
        self.assertEqual(self.cfg("targets", "--paths", "app/lib/foo.dart", "--full"),
                         "web\tcd app && melos run test:web:full\tadvisory\n" + e2e)

    def test_a_fix_round_never_runs_a_final_target_whole_again(self):
        # e2e (no scoped_command) and web (scoped) both become run: final; a fix round passes --fix, not --final
        self.write(OLD.replace("    run: critical\n", "    run: final\n").replace("    advisory: true\n", "    run: final\n"))
        foo = ("--paths", "app/lib/foo.dart")
        self.assertEqual(self.cfg("targets", *foo, "--final"),
                         "web\tcd app && flutter test --platform chrome test/foo_test.dart\ne2e\tcd app && melos run e2e\n")
        self.assertEqual(self.cfg("targets", *foo, "--fix"),  # scoped to the fix diff; the whole e2e ran at LAST
                         "web\tcd app && flutter test --platform chrome test/foo_test.dart\ne2e\t# DEFERRED whole suite\n")
        self.assertIn("e2e\tcd app && melos run e2e\n", self.cfg("targets", *foo, "--fix", "--critical"))  # FULL never ran yet
        self.assertEqual(self.cfg("targets", "--paths", "README.md", "--fix"), "")  # paths no target matches

    def test_bars_are_none_for_a_change_with_no_code(self):
        none = "BARS: NONE  WHY: no code paths (docs only)\n"
        self.write(OLD + "tests:\n  always: [app/test/guard_test.dart]\n")
        self.assertEqual(self.cfg("bars", "--paths", "docs/a.md", "README.md"), none)  # no ALWAYS: line either
        self.assertEqual(self.cfg("bars", "--paths", "docs/guide/setup.txt", "app/assets/logo.png", "LICENSE"), none)
        self.assertEqual(self.cfg("bars", "--critical", "--paths", "docs/a.md"), none)
        narrow = "BARS: NARROW  WHY: routine change\nALWAYS: app/test/guard_test.dart\n"
        for code in ("docs/src/x.ts", "docs/site/config.js", "docs/pages/intro.mdx"):  # a docs site is code
            self.assertEqual(self.cfg("bars", "--paths", code, "docs/a.md"), narrow)
        self.assertEqual(self.cfg("bars", "--paths", "docs/a.md", "src/x.ts"),
                         "BARS: NARROW  WHY: routine change\nALWAYS: app/test/guard_test.dart\n")
        self.assertEqual(self.cfg("bars"), "BARS: NARROW  WHY: routine change\nALWAYS: app/test/guard_test.dart\n")
        for gate in ("ci", "verify", "integrate"):
            self.write(OLD + f"gates:\n  full_bars: {gate}\nlimits:\n  ci_rounds: 3\n")
            self.assertEqual(self.cfg("bars", "--paths", "docs/a.md"), none)
            self.assertNotEqual(self.cfg("bars", "--paths", "docs/a.md", "src/x.ts"), none)
        self.write(OLD + "gates:\n  no_code_paths: ['*.txt']\n  full_paths: ['CODEOWNERS.md']\n")
        self.assertIn("PASS: ", self.cfg("check"))
        self.assertEqual(self.cfg("bars", "--paths", "notes.txt", "README.md"), none)
        self.assertEqual(self.cfg("bars", "--paths", "CODEOWNERS.md", "--final"), "BARS: FULL  WHY: gates.full_paths matches CODEOWNERS.md\n")

    def test_scoped_build_and_lint_print_with_their_package_placeholder(self):
        lint = "  lint: cd app && dart format --output=none --set-exit-if-changed .\n"
        scoped = lambda extra: OLD.replace(lint, lint + extra)
        self.write(scoped("  build_scoped: cd {package} && dart analyze\n  lint_scoped: cd {package} && dart format --output=none .\n"))
        self.assertIn("PASS: ", self.cfg("check"))
        self.assertEqual(self.cfg("cmd", "build_scoped", "--var", "package=app"), "cd app && dart analyze\n")
        self.assertEqual(self.cfg("cmd", "lint_scoped"), "cd {package} && dart format --output=none .\n")
        self.assertEqual(self.cfg("cmd", "build"), "cd app && melos run analyze\n")  # the repo-wide form stays for FULL
        self.write(OLD)  # unset: NIL, so the integrator runs the repo-wide build and lint as before
        self.cfg("cmd", "build_scoped", code=1)
        self.write(scoped("  lint_scoped: cd app && dart format .\n"))
        self.assertIn("commands.lint_scoped: 'cd app && dart format .' has no {package}", self.cfg("check", code=1))

    def test_bars_print_always_and_the_slow_files_a_change_touches_or_mirrors(self):
        for f in ("app/lib/bar.dart", "app/test/bar_test.dart"):
            (self.repo / f).write_text("")
        subprocess.run(["git", "-C", str(self.repo), "add", "app"], check=True)
        self.write(OLD + "tests:\n  always: [app/test/guard_test.dart]\n  slow: [app/test/foo_test.dart]\n")
        narrow = "BARS: NARROW  WHY: routine change\nALWAYS: app/test/guard_test.dart\n"
        self.assertEqual(self.cfg("bars", "--paths", "app/test/foo_test.dart"), narrow + "SLOW: app/test/foo_test.dart\n")
        self.assertEqual(self.cfg("bars", "--paths", "app/lib/foo.dart"), narrow + "SLOW: app/test/foo_test.dart\n")
        self.assertEqual(self.cfg("bars", "--paths", "app/lib/bar.dart", "app/test/bar_test.dart"), narrow)
        self.assertEqual(self.cfg("bars"), narrow)

    def test_a_split_test_mirrors_its_page_but_not_a_source_of_its_own(self):
        for f in ("app/test/foo_panels_test.dart", "app/lib/foo_bar.dart", "app/test/foo_bar_test.dart"):
            (self.repo / f).write_text("")
        subprocess.run(["git", "-C", str(self.repo), "add", "app"], check=True)
        self.write(OLD + "tests:\n  slow: [app/test/foo_panels_test.dart, app/test/foo_bar_test.dart]\n")
        narrow = "BARS: NARROW  WHY: routine change\n"
        # foo_panels_test splits foo_test; foo_bar_test mirrors foo_bar.dart, so a change to foo.dart leaves it out.
        self.assertEqual(self.cfg("bars", "--paths", "app/lib/foo.dart"), narrow + "SLOW: app/test/foo_panels_test.dart\n")
        self.assertEqual(self.cfg("bars", "--paths", "app/lib/foo_bar.dart"), narrow + "SLOW: app/test/foo_bar_test.dart\n")

    def test_check_warns_when_the_repo_path_has_a_space(self):
        self.assertNotIn("WARN", self.cfg("check"))
        self.repo = self.repo.rename(self.tmp / "my repo")
        self.assertIn("contains a space: melos splits it on Windows", self.cfg("check"))

    @unittest.skipIf(os.name == "nt", "the gh stub is a shell script")
    def test_dupes_lists_other_open_prs_and_remote_branches_for_the_ticket(self):
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run(git + ["commit", "-qm", "x"], check=True)
        self.assertIn("WARN: remote branches not checked", self.cfg("dupes", "--ticket", "PD-12", "--branch", "feat/PD-12"))
        bare = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        subprocess.run(git + ["remote", "add", "origin", str(bare)], check=True)
        for b in ("feat/PD-12", "feat/PD-12-s2", "fix/pd-12-retry", "feat/PD-123", "chore/PD-12-x", "fix/PD-12-old"):
            subprocess.run(git + ["push", "-q", "origin", f"HEAD:refs/heads/{b}"], check=True)
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        prs = ('[{"number":7,"headRefName":"chore/PD-12-x","url":"u7","title":"x"},'
               '{"number":8,"headRefName":"feat/PD-12","url":"u8","title":"PD-12"},'
               '{"number":9,"headRefName":"feat/PD-123","url":"u9","title":"PD-123"},'
               '{"number":10,"headRefName":"docs/y","url":"u10","title":"Follow PD-12 up"},'
               '{"number":5,"headRefName":"fix/PD-12-old","url":"u5","title":"PD-12","state":"MERGED"},'
               '{"number":4,"headRefName":"feat/PD-12-v0","url":"u4","title":"PD-12","state":"CLOSED"}]')
        (bin_ / "gh").write_text(f"#!/bin/sh\necho '{prs}'\n")
        (bin_ / "gh").chmod(0o755)
        self.env["PATH"] = f"{bin_}{os.pathsep}{self.env['PATH']}"
        self.assertEqual(self.cfg("dupes", "--ticket", "PD-12", "--branch", "feat/PD-12", "--branch", "feat/PD-12-s2", code=3),
                         "DUPE: pr chore/PD-12-x u7\nDUPE: pr docs/y u10\nDUPE: branch fix/pd-12-retry\n")
        (bin_ / "gh").write_text("#!/bin/sh\nexit 1\n")
        out = self.cfg("dupes", "--ticket", "PD-99", "--branch", "feat/PD-99")
        self.assertEqual(out.splitlines()[0][:40], "WARN: open PRs not checked: gh did not a")
        self.assertNotIn("DUPE", out)

    def test_ci_tier_runs_light_and_defers_targets_to_ci(self):
        self.write(OLD + "gates:\n  full_bars: ci\nlimits:\n  ci_rounds: 3\n")
        self.assertNotIn("WARN", self.cfg("check"))
        self.assertEqual(self.cfg("bars", "--paths", "app/pubspec.lock"), "BARS: LOCAL  WHY: gates.full_bars is ci\nDEFERRED: ci\n")
        self.assertEqual(self.cfg("bars", "--critical"), "BARS: LOCAL  WHY: gates.full_bars is ci\nDEFERRED: ci (critical change)\n")
        # a fix round passes --final while FULL never ran: under ci it stays LOCAL (whole folders run once, at LAST)
        for fix in (("--final", "--paths", "app/lib/foo.dart"), ("--final", "--critical", "--paths", "app/pubspec.lock")):
            self.assertTrue(self.cfg("bars", *fix).startswith("BARS: LOCAL  WHY: gates.full_bars is ci\nDEFERRED: ci"))
        paths = ("--critical", "--final", "--paths", "app/lib/foo.dart")
        self.assertEqual(self.cfg("targets", *paths), "web\t# DEFERRED to CI\tadvisory\ne2e\t# DEFERRED to CI\n")
        self.assertIn("flutter test --platform chrome", self.cfg("targets", *paths, "--verify"))
        self.assertEqual(self.cfg("cmd", "test_one"), "cd {package} && flutter test {tests}\n")  # no test_local: test_one
        self.write(OLD.replace("  build:", "  test_local: cd {package} && flutter test -x widget {tests}\n  build:")
                   + "gates:\n  full_bars: ci\nlimits:\n  ci_rounds: 3\n")
        self.assertEqual(self.cfg("cmd", "test_one"), "cd {package} && flutter test -x widget {tests}\n")
        (self.repo / ".tempo" / "config.local.yaml").write_text(  # a slow laptop caps the command its tier runs
            "commands:\n  test_local: cd {package} && flutter test -j 2 -x widget {tests}\n  test_one: cd {package} && flutter test -j 2 {tests}\n")
        self.assertEqual(self.cfg("cmd", "test_one"), "cd {package} && flutter test -j 2 -x widget {tests}\n")
        (self.repo / ".tempo" / "config.local.yaml").unlink()
        self.write(OLD.replace("  build:", "  test_local: cd {package} && flutter test -x widget {tests}\n  build:"))
        self.assertEqual(self.cfg("cmd", "test_one"), "cd {package} && flutter test {tests}\n")  # other tiers ignore it
        self.write(OLD + "gates:\n  full_bars: ci\n")
        self.assertIn("limits.ci_rounds is 0", self.cfg("check"))
        self.write(OLD.replace("draft: false", "draft: true") + "limits:\n  ci_rounds: 2\n")
        self.assertIn("a draft PR never merges", self.cfg("check"))
        self.write(OLD.replace("  draft: false", "  draft: false\n  required_checks: [ci-gate, ai-review]") + "limits:\n  ci_rounds: 2\n")
        self.assertNotIn("WARN", self.cfg("check"))
        self.write(OLD.replace("  draft: false", "  draft: false\n  required_checks: ['flutter (core)']"))
        self.assertIn("pr.required_checks.0", self.cfg("check", code=1))  # the spawn guard refuses parentheses
        for name in ("ci gate", "ci-gate,ai-review"):  # the watcher splits a --require value on spaces and commas
            self.write(OLD.replace("  draft: false", f"  draft: false\n  required_checks: ['{name}']"))
            self.assertIn("pr.required_checks.0", self.cfg("check", code=1))

    def test_a_run_ci_target_never_prints_without_verify(self):
        self.write(OLD.replace("    run: critical\n", "    run: ci\n"))
        for flags in ((), ("--critical",), ("--full",), ("--critical", "--full", "--final")):
            self.assertNotIn("e2e", self.cfg("targets", *flags, "--paths", "app/lib/foo.dart"), flags)
            self.assertNotIn("e2e", self.cfg("targets", *flags), flags)
        self.assertNotIn("e2e", self.cfg("targets", "--full", "--verify"))  # not even /tempo:verify runs it

    def test_the_machine_override_merges_last_and_its_absence_changes_nothing(self):
        before = self.cfg("resolve")
        local = self.repo / ".tempo" / "config.local.yaml"
        local.write_text("limits:\n  max_parallel_builders: 1\ncommands:\n  test_one: cd {package} && flutter test -j 2 {tests}\n")
        out = self.cfg("check")
        self.assertTrue(out.rstrip().endswith(str(local)), out)
        self.assertNotIn("WARN", out)
        self.assertEqual(self.cfg("cmd", "test_one"), "cd {package} && flutter test -j 2 {tests}\n")
        self.assertIn('"max_parallel_builders": 1', self.cfg("resolve"))
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run(git + ["commit", "-qm", "x"], check=True)
        wt = self.tmp / "wt"
        subprocess.run(git + ["worktree", "add", "-q", "--detach", str(wt)], check=True)
        (wt / ".tempo").mkdir()
        (wt / ".tempo" / "config.yaml").write_text(OLD)
        self.assertIn("-j 2", self.cfg("--repo", wt, "cmd", "test_one"))  # a linked worktree uses the main checkout's
        subprocess.run(git + ["add", "-f", ".tempo/config.local.yaml"], check=True)
        self.assertIn("is committed", self.cfg("check"))
        local.write_text("limits:\n  max_parallel_builders: 0\n")
        self.assertIn("max_parallel_builders", self.cfg("check", code=1))
        local.unlink()
        self.assertEqual(self.cfg("resolve"), before)

    def test_the_heavy_load_keys_are_checked_per_machine(self):
        self.assertIn('"heavy_max_load": 1.5', self.cfg("resolve"))  # the defaults
        local = self.repo / ".tempo" / "config.local.yaml"
        local.write_text("limits:\n  heavy_max_load: 2.5\n  heavy_min_free_mb: 2048\n  heavy_load_wait_minutes: 10\n")
        self.assertNotIn("WARN", self.cfg("check"))
        out = self.cfg("resolve")
        for want in ('"heavy_max_load": 2.5', '"heavy_min_free_mb": 2048', '"heavy_load_wait_minutes": 10'):
            self.assertIn(want, out)
        local.write_text("limits:\n  heavy_max_load: 0\n  heavy_min_free_mb: 0\n")  # 0 turns each check off
        self.assertNotIn("WARN", self.cfg("check"))
        for bad in ("heavy_max_load: -1", "heavy_min_free_mb: lots", "heavy_load_wait_minutes: 0"):
            local.write_text(f"limits:\n  {bad}\n")
            self.assertIn(bad.split(":")[0], self.cfg("check", code=1), bad)

    def test_sync_merged_is_a_tracker_event(self):
        self.write(OLD.split("task:")[0] + TRACKERS.replace("sync: {pr: In review}", "sync: {pr: In review, merged: Done}"))
        self.assertNotIn("WARN", self.cfg("check"))
        self.assertEqual(self.cfg("sync", "merged", "--text", "POD-3"), "SYNC: OFF (jira POD-3: nothing set for merged)\n")
        self.assertEqual(self.cfg("sync", "merged", "--text", "#215"),
                         "WARN: 215 not moved: sync.project names no GitHub Projects board\n")

    def test_sync_of_a_card_already_in_the_status_is_ok_not_a_warn(self):  # #220
        self.write(OLD.split("task:")[0] + TRACKERS.replace("sync: {assign: true, start: In Progress}",
                                                            "sync: {start: In Progress, pr: In Review}"))
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.2.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True)
        # a fake atl as the real one answers for a card already in In Review: `jira get` shows the status line,
        # `jira move` finds no transition to the status the card is in and dies with atl's own message
        (d / "atl.py").write_text(
            "import json, sys\n"
            "cmd, key = sys.argv[2], sys.argv[3]\n"
            "if cmd == 'get':\n"
            "    if '--json' in sys.argv:\n"
            "        print(json.dumps({'key': key, 'fields': {'summary': 'Second PR', 'status': {'name': 'In Review'}}}))\n"
            "    else:\n"
            "        print(f'# {key}: Second PR')\n"
            "        print(f'https://x.atlassian.net/browse/{key}  [work]')\n"
            "        print('type: Story | status: In Review | priority: Medium')\n"
            "    sys.exit(0)\n"
            "if cmd in ('move', 'transition'):\n"
            "    sys.exit(f\"atl: no transition '{sys.argv[4]}' for {key}; available: 21 Done -> Done\")\n"
            "sys.exit(f'atl: unexpected {sys.argv[1:]}')\n")
        out = self.cfg("sync", "pr", "--text", "POD-3")
        self.assertNotIn("WARN", out)
        self.assertEqual(out, "SYNC: OK (already in In Review)\n")

    def qa(self, *args, code=0):
        import json
        out = self.cfg("qa", *args, code=code)
        return json.loads(out) if code == 0 else out

    def test_qa_prints_the_surfaces_a_change_needs_in_start_order(self):
        self.write(OLD + "env:\n  PORT: '3000'\n" + QA)
        names = lambda d: [s["name"] for s in d["surfaces"]]
        self.assertEqual(names(self.qa("--paths", "server/x.ts")), ["stack", "api"])
        self.assertEqual(names(self.qa("--paths", "apps/coach/lib/main.dart")), ["stack", "api", "coach-web"])
        self.assertEqual(names(self.qa("--paths", "README.md")), ["stack"])  # no paths: always
        out = self.qa()
        self.assertEqual(names(out), ["stack", "api", "coach-web", "coach-android"])
        prefix = 'export PORT="3000"; '
        self.assertEqual(out["surfaces"][1]["start"], prefix + "cd server && pnpm start:dev")
        self.assertEqual(out["surfaces"][3]["screenshot"], prefix + "adb exec-out screencap -p > {out}")  # {out} stays for QA
        self.assertEqual(out["surfaces"][1]["url"], "http://localhost:3000")
        self.assertEqual(out["accounts"], [{"role": "coach", "user": "c@x.io"}])
        self.assertEqual(out["seed"], prefix + "pnpm seed")
        self.assertTrue(out["live"])

    def test_qa_falls_back_to_run_app_and_is_nil_without_either(self):
        self.assertIn("NIL", subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo",
                                             str(self.repo), "qa"], capture_output=True, text=True, env=self.env).stderr)
        self.qa(code=1)
        self.write(OLD.replace("commands:\n", "commands:\n  run_app: npm start\n"))
        self.assertEqual(self.qa()["surfaces"], [{"name": "app", "kind": "cli", "start": "npm start"}])
        self.write(OLD + "qa:\n  live: false\n")
        self.assertEqual(self.qa(), {"live": False, "surfaces": [], "accounts": [], "seed": None})

    def test_qa_limitations_print_only_when_set(self):
        self.write(OLD + QA)
        self.assertNotIn("limitations", self.qa())  # the defaults print what they printed before
        lims = "  limitations:\n    - {name: payments-sandbox, why: no sandbox account on dev machines}\n"
        self.write(OLD + QA + lims)
        self.assertNotIn("WARN", self.cfg("check"))
        self.assertEqual(self.qa()["limitations"], [{"name": "payments-sandbox", "why": "no sandbox account on dev machines"}])
        self.write(OLD + "qa:\n" + lims)  # no surface: NIL, and the limits still reach the architect
        err = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(self.repo), "qa"],
                             capture_output=True, text=True, env=self.env).stderr
        self.assertIn("NIL", err)
        self.assertIn("LIMIT: payments-sandbox: no sandbox account on dev machines", err)
        self.write(OLD + "qa:\n  limitations:\n    - {name: payments-sandbox}\n")
        self.assertIn("why", self.cfg("check", code=1))

    def test_an_unset_qa_secret_warns_and_other_unset_vars_still_fail(self):
        self.env.pop("TEMPO_TEST_UNSET", None)
        self.write(OLD + 'qa:\n  live: false\n  accounts:\n    - {role: admin, user: a@x.io, password: "${env:TEMPO_TEST_UNSET}"}\n')
        self.assertIn("WARN: qa.accounts[0].password: environment variable TEMPO_TEST_UNSET is not set", self.cfg("check"))
        self.assertEqual(self.qa()["accounts"][0]["password"], "${env:TEMPO_TEST_UNSET}")  # left as written
        self.write(OLD + 'env:\n  X: "${env:TEMPO_TEST_UNSET}"\nqa:\n  seed: "echo ${env:TEMPO_TEST_UNSET}"\n')
        self.assertIn("qa.seed: environment variable TEMPO_TEST_UNSET is not set", self.cfg("check", code=1))

    def test_validation_prints_the_workspace_steps_and_teardown(self):
        self.cfg("validation", code=1)  # no workspace file
        (self.tmp / ".tempo").mkdir()
        (self.tmp / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\nrepos:\n  repo: {path: repo}\nvalidation:\n"
            "  steps: ['docker compose -f ${workspace}/dc.yml up -d']\n  teardown: [docker compose down]\n")
        self.assertEqual(json.loads(self.cfg("validation")),
                         {"root": str(self.tmp), "steps": [f"docker compose -f {self.tmp}/dc.yml up -d"],
                          "teardown": ["docker compose down"]})
        (self.tmp / ".tempo" / "workspace.yaml").write_text("version: 1\nworkspace: {name: w}\nrepos:\n  repo: {path: repo}\n")
        self.assertEqual(json.loads(self.cfg("validation")), {"root": str(self.tmp), "steps": [], "teardown": []})

    def test_a_workspace_root_reads_its_own_machine_file(self):
        (self.tmp / ".tempo").mkdir()
        (self.tmp / ".tempo" / "workspace.yaml").write_text("version: 1\nworkspace: {name: w}\nrepos:\n  repo: {path: repo}\n")
        ws = lambda: json.loads(self.cfg("resolve", "--repo", str(self.tmp)))["config"]["limits"]["max_parallel_children"]
        self.assertEqual(ws(), 2)
        (self.repo / ".tempo" / "config.local.yaml").write_text("limits:\n  max_parallel_children: 1\n")
        self.assertEqual(ws(), 2)  # a repo's machine file is not the parent's
        (self.tmp / ".tempo" / "config.local.yaml").write_text("limits:\n  max_parallel_children: 3\n")
        self.assertEqual(ws(), 3)
        self.assertIn("PASS", self.cfg("check", "--repo", str(self.tmp)))

    def test_language_is_one_key_commits_and_prs_follow_unless_set(self):
        langs = lambda: (lambda n: (n["language"], n["commit_language"], n["pr_language"]))(
            json.loads(self.cfg("names", "--ticket", "X-2")))
        self.assertEqual(langs(), ("en", "en", "en"))  # nothing set: English, as before
        self.write("language: pt-BR\n" + OLD)
        self.assertEqual(langs(), ("pt-BR", "pt-BR", "pt-BR"))
        resolved = json.loads(self.cfg("resolve"))["config"]
        self.assertEqual((resolved["git"]["commit"]["language"], resolved["pr"]["language"]), ("pt-BR", "pt-BR"))
        self.write("language: pt-BR\n" + OLD.replace('    message: "', '    language: en\n    message: "'))
        self.assertEqual(langs(), ("pt-BR", "en", "pt-BR"))
        self.write(OLD.replace("  draft: false\n", "  draft: false\n  language: es\n"))  # a 0.40 config with pr.language
        self.assertEqual(langs(), ("en", "en", "es"))
        self.write("language: Portuguese\n" + OLD)
        self.assertIn("language: 'Portuguese' does not match", self.cfg("check", code=1))
        # a workspace sets it for every repo; the repo's own file wins
        self.write(OLD)
        (self.tmp / ".tempo").mkdir()
        (self.tmp / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\ndefaults: {language: es}\nrepos:\n  repo: {path: repo, language: pt-BR}\n")
        self.assertEqual(langs(), ("pt-BR", "pt-BR", "pt-BR"))
        self.assertEqual(json.loads(self.cfg("resolve", "--repo", str(self.tmp)))["config"]["language"], "es")
        self.write("language: fr\n" + OLD)
        self.assertEqual(langs(), ("fr", "fr", "fr"))

    def test_language_keys_follow_without_turning_changed_and_bad_values_fail_cleanly(self):
        rows = lambda: {r["key"]: r for r in json.loads(self.cfg("keys", "git.commit.language", "pr.language",
                                                                  "language", "--format", "json"))}
        self.write("language: pt-BR\n" + OLD)
        self.cfg("record", "--source", "detected", "language", "git.commit.language", "pr.language")
        self.assertEqual(rows()["pr.language"]["value"], None)  # follows language: not pinned in the record
        self.write("language: es\n" + OLD)
        r = rows()
        self.assertEqual((r["language"]["flag"], r["pr.language"]["flag"], r["git.commit.language"]["flag"]),
                         ("CHANGED", "", ""))
        # a record from before 0.41.0 holds the old default "en" for a key no file sets: not CHANGED either
        (self.repo / ".tempo" / "init-answers.yaml").write_text(
            "keys:\n  pr.language: {source: default, value: en, at: '2026-11-01'}\n")
        self.assertEqual(rows()["pr.language"]["flag"], "")
        # a detected or answered "en" was the team's choice, which no file kept: CHANGED, so init asks again
        (self.repo / ".tempo" / "init-answers.yaml").write_text(
            "keys:\n  pr.language: {source: detected, value: en, at: '2026-11-01'}\n")
        self.assertEqual(rows()["pr.language"]["flag"], "CHANGED")
        self.write(OLD)  # an English project: the detected "en" is still what PRs get, so nothing to ask
        self.assertEqual(rows()["pr.language"]["flag"], "")
        self.write(OLD.replace("  draft: false\n", "  draft: false\n  language: Portuguese\n"))
        self.assertIn("pr.language: 'Portuguese' does not match", self.cfg("check", code=1))
        self.write("language: null\n" + OLD)  # null is the default, en
        self.assertEqual(json.loads(self.cfg("names", "--ticket", "X-2"))["language"], "en")
        for empty in ("git:\n  commit:\n", "pr:\n"):  # every child line commented out: a clean FAIL, no traceback
            self.write("version: 1\n" + empty)
            out = self.cfg("check", code=1)
            self.assertIn("None is not of type 'object'", out)
            self.assertNotIn("Traceback", out)

    def test_a_hand_set_default_branch_pattern_beats_the_remote_words(self):
        g = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*g, "commit", "-qm", "x"], check=True)
        subprocess.run([*g, "update-ref", "refs/remotes/origin/feature/X-1", "HEAD"], check=True)
        names = lambda: json.loads(self.cfg("names", "--ticket", "X-2"))
        self.assertEqual((names()["branch"], names()["branch_convention"]), ("feature/X-2", "remote branches: feature/ for feat"))
        self.write(OLD.replace("git:\n", 'git:\n  branch: "{type}/{ticket}"\n'))  # the default, written by hand
        self.assertEqual((names()["branch"], names()["branch_convention"]), ("feat/X-2", "config"))

    def test_qa_needs_must_name_an_earlier_surface(self):
        self.write(OLD + QA.replace("needs: [stack]", "needs: [coach-web]"))
        self.assertIn("qa.surfaces.api.needs: 'coach-web' is not a surface listed before it", self.cfg("check", code=1))

    def test_stale_after_days_schema(self):
        self.write(OLD + "distill:\n  stale_after_days: 0\n")
        self.assertIn("PASS", self.cfg("check"))
        self.write(OLD + "distill:\n  stale_after_days: 3650\n")
        self.assertIn("PASS", self.cfg("check"))
        self.assertEqual(json.loads(self.cfg("resolve"))["config"]["distill"]["stale_after_days"], 3650)
        for bad in ("-1", "3651", "soon"):
            self.write(OLD + f"distill:\n  stale_after_days: {bad}\n")
            self.assertIn("stale_after_days", self.cfg("check", code=1))

    def test_distill_suggest_after(self):
        self.assertEqual(json.loads(self.cfg("resolve"))["config"]["distill"],
                         {"suggest_after": 10, "abandoned_after_days": 30, "stale_after_days": 14, "archive_days": 90})
        self.write(OLD + "distill:\n  suggest_after: 0\n")
        self.assertIn("PASS", self.cfg("check"))
        self.assertEqual(json.loads(self.cfg("resolve"))["config"]["distill"]["suggest_after"], 0)
        self.write(OLD + "distill:\n  suggest_after: -1\n")
        self.assertIn("suggest_after", self.cfg("check", code=1))
        self.write(OLD + "distill:\n  abandoned_after_days: 0\n  archive_days: 0\n")
        self.assertIn("PASS", self.cfg("check"))
        self.write(OLD + "distill:\n  archive_days: -1\n")
        self.assertIn("archive_days", self.cfg("check", code=1))
        self.write(OLD + "distill:\n  after: 5\n")
        self.assertIn("after", self.cfg("check", code=1))

    def test_docs_home_adr_and_update_are_per_repo_and_listed_only_when_active_or_set(self):
        docs = lambda *a: json.loads(self.cfg("docs", "--format", "json", *a))
        out = docs()
        self.assertEqual((out["home"], out["adr"], out["home_active"], out["update"], out["files"]),
                         (".tempo/docs", ".tempo/docs/adr", False, True, []))  # 0.46.0: a local home by default
        self.assertEqual(json.loads(self.cfg("resolve"))["config"]["docs"]["adr"], ".tempo/docs/adr")
        for f in ("README.md", "docs/arch.md", "docs/index.md", "docs/adr/0001-x.md", "docs/drafts/y.md", "notes/n.md",
                  "decisions/0001-d.md", "src/a.py"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("x")
        rel = lambda: [str(Path(f).relative_to(self.repo)) for f in docs()["files"]]
        # an unmarked docs/ is not a docs home: the list is what docs.paths says, as before 0.42.0
        self.write(OLD + "docs:\n  paths: [README.md]\n")
        self.assertEqual((rel(), docs()["home_active"]), (["README.md"], False))
        (self.repo / "docs/index.md").write_text("# Docs\n\n<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n")
        self.assertEqual((rel(), docs()["home_active"]), (["README.md", "docs/index.md", "docs/arch.md", "docs/adr/0001-x.md",
                                                           "docs/drafts/y.md"], True))  # the marked home: listed whole
        self.assertEqual(self.cfg("docs"), "".join(f"{self.repo / r}\n" for r in rel()))  # plain output: the list
        (self.repo / "docs/index.md").write_text("# Docs\n")
        self.write(OLD + "docs:\n  paths: [notes, docs]\n  exclude: [docs/drafts/*]\n  home: ./notes/\n  update: false\n")
        self.assertIn("PASS", self.cfg("check"))
        out = docs()
        self.assertEqual((out["home"], out["adr"], out["home_active"], out["update"]), ("notes", "notes/adr", False, False))
        self.assertEqual(rel(), ["docs/index.md", "notes/n.md", "docs/arch.md", "docs/adr/0001-x.md"])  # set home: listed; once each, excludes hold
        self.write(OLD + "docs:\n  adr: decisions\n")
        self.assertEqual((docs()["adr"], rel()), ("decisions", ["decisions/0001-d.md"]))  # a set adr alone: listed alone
        rows = {r["key"]: r for r in json.loads(self.cfg("keys", "docs", "--format", "json"))}
        self.assertEqual((rows["docs.home"]["value"], rows["docs.home"]["file"]), (".tempo/docs", "default"))
        self.assertEqual((rows["docs.adr"]["value"], rows["docs.adr"]["file"]), ("decisions", "config"))
        for bad, msg in (("home: 3", "docs.home: 3 is not of type 'string'"), ("update: maybe", "'maybe' is not of type 'boolean'"),
                         ("home: ../other", "SHALL be a folder inside the repo"), ("adr: /abs/adr", "SHALL be a folder inside the repo"),
                         ("home: .", "is the repo root"), ("adr: ./", "is the repo root"), ("home: ./.", "is the repo root"),
                         ("adrs: x", "adrs")):
            self.write(OLD + f"docs:\n  {bad}\n")
            self.assertIn(msg, self.cfg("check", code=1))
        self.write(OLD)
        local = self.repo / ".tempo" / "config.local.yaml"
        local.write_text("version: 1\ndocs:\n  update: false\n")  # docs are shared: a machine file's block is ignored, with a warning
        self.assertIn("config.local.yaml: docs: ignored here; the docs are shared, not per machine", self.cfg("check"))
        self.assertIn("docs: ignored here", self.cfg("check", local))
        self.assertTrue(docs()["update"])
        local.unlink()
        # a workspace: defaults: and a repo entry may set them, the last block wins; the top-level docs: may not
        (self.tmp / ".tempo").mkdir()
        ws = self.tmp / ".tempo" / "workspace.yaml"
        ws.write_text("version: 1\nworkspace: {name: w}\ndefaults:\n  docs: {update: false, home: handbook}\n"
                      "repos:\n  repo: {path: repo, docs: {home: notes}}\n")
        self.assertIn("PASS", self.cfg("check"))
        out = docs()
        self.assertEqual((out["home"], out["update"]), ("notes", False))
        self.write(OLD + "docs:\n  update: true\n")
        self.assertTrue(docs()["update"])
        ws.write_text("version: 1\nworkspace: {name: w}\ndocs: {paths: [shared], update: false}\nrepos:\n  repo: {path: repo}\n")
        self.assertIn("docs.update: belongs in a repo entry", self.cfg("check", code=1))
        # the workspace's own excludes, written from its root, hold for the repo's home too
        (self.repo / "docs/index.md").write_text("<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n")
        ws.write_text("version: 1\nworkspace: {name: w}\ndocs: {paths: [repo/README.md], exclude: ['repo/docs/drafts/**']}\n"
                      "repos:\n  repo: {path: repo}\n")
        self.write(OLD)
        self.assertEqual(rel(), ["README.md", "docs/index.md", "docs/arch.md", "docs/adr/0001-x.md"])

    def test_docs_ref_reads_the_committed_docs_and_a_building_home_is_not_active(self):
        docs = lambda *a: json.loads(self.cfg("docs", "--format", "json", *a))
        rel = lambda out: [str(Path(f).relative_to(self.repo)) for f in out["files"]]
        stamp = "<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n"
        for f, text in (("docs/index.md", "# Docs\n\n" + stamp), ("docs/arch.md", "x"), ("docs/adr/0001-x.md", "x"),
                        ("notes/ü.md", "x")):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text(text, encoding="utf-8")
        self.write(OLD + "docs:\n  paths: [notes, missing.md]\n")
        g = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*g, "add", "-A"], check=True)
        subprocess.run([*g, "commit", "-qm", "docs"], check=True)
        # uncommitted: a new doc, a deleted one and an index whose stamp was removed
        (self.repo / "docs/new.md").write_text("x")
        (self.repo / "docs/arch.md").unlink()
        (self.repo / "docs/index.md").write_text("# Docs\n")
        self.assertEqual((rel(docs()), docs()["home_active"]), (["notes/ü.md"], False))
        out = docs("--ref", "HEAD")
        self.assertEqual((rel(out), out["home_active"]),
                         (["docs/index.md", "notes/ü.md", "docs/arch.md", "docs/adr/0001-x.md"], True))
        r = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(self.repo), "docs", "--ref", "HEAD"],
                           capture_output=True, text=True, env=self.env)
        self.assertIn("WARN: docs path not found in HEAD:", r.stderr)
        self.assertIn("cannot list its files", self.cfg("docs", "--ref", "no-such-ref", code=1))
        # a build in progress: the building line keeps the home inactive, even next to an old stamp
        (self.repo / "docs/index.md").write_text("# Docs\n<!-- tempo-docs: building -->\n" + stamp)
        self.assertFalse(docs()["home_active"])
        (self.repo / "docs/index.md").write_text("# Docs\n" + stamp)
        self.assertTrue(docs()["home_active"])

    def test_a_docs_home_s_acks_file_is_no_code(self):
        self.write(OLD + "docs:\n  home: docs\n")
        self.assertIn("BARS: NONE", self.cfg("bars", "--paths", "docs/a.md", "docs/.acks.json"))
        self.assertNotIn("BARS: NONE", self.cfg("bars", "--paths", "docs/a.md", "app/.acks.json"))

    def test_the_default_home_is_local_read_from_the_disk_and_a_worktree_reads_the_main_checkout_s(self):
        docs = lambda *a, repo=None: json.loads(subprocess.run(
            [*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(repo or self.repo), "docs", "--format", "json", *a],
            capture_output=True, text=True, env=self.env, check=True).stdout)
        home = self.repo / ".tempo" / "docs"
        out = docs()
        self.assertEqual((out["home"], out["home_abs"], out["home_local"], out["legacy_home"], out["scope"], out["layers"]),
                         (".tempo/docs", str(home), True, False, "", [{"role": "repo", "home_abs": str(home), "active": False}]))
        self.write(OLD + "docs:\n  home: .tempo/handbook\n")
        self.assertIn("PASS", self.cfg("check"))  # a home under .tempo/ is a folder inside the repo
        self.write(OLD)
        (home / "adr").mkdir(parents=True)
        (home / "index.md").write_text("# Docs\n\n<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n")
        (home / "arch.md").write_text("x")
        (home / "adr" / "0001-x.md").write_text("x")
        g = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*g, "add", "app", ".gitignore"], check=True)
        subprocess.run([*g, "commit", "-qm", "one"], check=True)
        want = [str(home / f) for f in ("index.md", "arch.md", "adr/0001-x.md")]
        for args in ((), ("--ref", "HEAD")):  # git holds no copy: the disk's docs, whatever --ref says
            out = docs(*args)
            self.assertEqual((out["files"], out["home_active"]), (want, True), args)
        wt = self.tmp / "wt"
        subprocess.run([*g, "worktree", "add", "-q", str(wt)], check=True)
        out = docs("--ref", "HEAD", repo=wt)  # a task worktree has no .tempo/docs: the main checkout's
        self.assertEqual((out["home"], out["home_abs"], out["home_active"], out["files"]),
                         (".tempo/docs", str(home), True, want))
        (self.repo / "app" / "notes").mkdir()
        (self.repo / ".gitignore").write_text(".fvm\nnotes/\n")
        self.write(OLD + "docs:\n  home: app/notes\n")
        self.assertTrue(docs()["home_local"])  # a gitignored folder is a local home too
        self.write(OLD + "docs:\n  home: app\n")
        self.assertFalse(docs()["home_local"])
        self.assertEqual(docs(repo=self.repo / "app")["scope"], "app")  # a package of a monorepo: its path

    def test_a_tempo_docs_home_from_before_0_45_stays_the_home_until_docs_home_is_set(self):
        docs = lambda *a: json.loads(self.cfg("docs", "--format", "json", *a))
        (self.repo / "docs" / "adr").mkdir(parents=True)
        (self.repo / "docs" / "index.md").write_text("# Docs\n<!-- tempo-docs: building -->\n")
        out = docs()
        self.assertEqual((out["home"], out["adr"], out["legacy_home"], out["home_local"], out["home_abs"]),
                         ("docs", "docs/adr", True, False, str(self.repo / "docs")))
        rows = {r["key"]: r for r in json.loads(self.cfg("keys", "docs.home", "--format", "json"))}
        self.assertEqual((rows["docs.home"]["value"], rows["docs.home"]["file"]), ("docs", "default"))
        self.write(OLD + "docs:\n  adr: {svc: svc/adr}\n")  # an area map without "*": the default follows the home
        self.assertEqual((docs()["adr"], docs()["legacy_home"]), ("docs/adr", True))
        self.write(OLD + "docs:\n  home: docs\n")  # pinned: no longer the legacy rule (no move offer)
        self.assertEqual((docs()["home"], docs()["legacy_home"]), ("docs", False))
        self.write(OLD + "docs:\n  home: .tempo/docs\n")
        self.assertEqual((docs()["home"], docs()["adr"], docs()["legacy_home"]), (".tempo/docs", ".tempo/docs/adr", False))
        self.write(OLD)
        (self.repo / "docs" / "index.md").write_text("# Plain docs\n")  # a docs/ TEMPO never built: not a home
        self.assertEqual((docs()["home"], docs()["legacy_home"]), (".tempo/docs", False))
        g = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        (self.repo / "docs" / "index.md").write_text("<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n")
        subprocess.run([*g, "add", "docs"], check=True)
        subprocess.run([*g, "commit", "-qm", "docs"], check=True)
        (self.repo / "docs" / "index.md").write_text("# moved away\n")
        self.assertEqual((docs()["home"], docs("--ref", "HEAD")["home"]), (".tempo/docs", "docs"))  # --ref: the commit's

    def test_docs_layers_put_the_workspace_s_docs_first(self):
        (self.tmp / ".tempo" / "docs").mkdir(parents=True)
        (self.tmp / ".tempo" / "docs" / "index.md").write_text("<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n")
        (self.tmp / ".tempo" / "workspace.yaml").write_text("version: 1\nworkspace: {name: w}\nrepos:\n  repo: {path: repo}\n")
        out = json.loads(self.cfg("docs", "--format", "json"))
        self.assertEqual(out["layers"], [{"role": "workspace", "home_abs": str(self.tmp / ".tempo" / "docs"), "active": True},
                                         {"role": "repo", "home_abs": str(self.repo / ".tempo" / "docs"), "active": False}])

    def test_a_package_s_own_tempo_folder_layers_over_the_toplevel_s(self):
        stamp = "<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n"
        pkg = self.repo / "packages" / "api"
        (pkg / ".tempo" / "docs").mkdir(parents=True)
        (pkg / ".tempo" / "config.yaml").write_text("version: 1\ngit: {base_branch: release}\ndocs: {paths: [README.md]}\n")
        (pkg / "README.md").write_text("x")
        (pkg / ".tempo" / "docs" / "index.md").write_text(stamp)
        (self.repo / ".tempo" / "docs").mkdir(parents=True)
        (self.repo / ".tempo" / "docs" / "index.md").write_text(stamp)
        (self.tmp / ".tempo" / "docs").mkdir(parents=True)
        (self.tmp / ".tempo" / "docs" / "shared.md").write_text(stamp)
        (self.tmp / ".tempo" / "workspace.yaml").write_text("version: 1\nworkspace: {name: w}\nrepos:\n  repo: {path: repo}\n")
        run = lambda *a, repo=pkg: subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(repo), *a],
                                                  capture_output=True, text=True, env=self.env, check=True).stdout
        self.assertEqual(json.loads(run("resolve", repo=self.repo))["config"]["git"]["base_branch"], "develop")
        self.assertEqual(json.loads(run("resolve"))["config"]["git"]["base_branch"], "release")  # the package's own
        out = json.loads(run("docs", "--format", "json"))
        self.assertEqual([(l["role"], l["home_abs"], l["active"]) for l in out["layers"]],
                         [("workspace", str(self.tmp / ".tempo" / "docs"), False),
                          ("repo", str(self.repo / ".tempo" / "docs"), True),
                          ("package", str(pkg / ".tempo" / "docs"), True)])
        self.assertEqual((out["scope"], out["adr_abs"]), ("packages/api", str(self.repo / ".tempo" / "docs" / "adr")))
        self.assertEqual(out["files"], [str(pkg / "README.md"), str(self.repo / ".tempo" / "docs" / "index.md"),
                                        str(pkg / ".tempo" / "docs" / "index.md")])  # docs: paths from the package
        (self.tmp / ".tempo" / "docs" / "index.md").write_text(stamp)  # the workspace layer turns ACTIVE: listed first
        self.assertEqual(run("docs").splitlines()[:2], [str(self.tmp / ".tempo" / "docs" / "index.md"),
                                                        str(self.tmp / ".tempo" / "docs" / "shared.md")])
        (pkg / ".tempo" / "config.yaml").write_text("version: 1\ndocs: {home: notes}\n")
        self.assertEqual(json.loads(run("docs", "--format", "json"))["home"], "packages/api/notes")

    def test_a_committed_tempo_docs_is_a_tracked_home(self):
        (self.repo / ".tempo" / "docs").mkdir(parents=True)
        (self.repo / ".tempo" / "docs" / "index.md").write_text("x")
        subprocess.run(["git", "-C", str(self.repo), "add", "-f", ".tempo/docs/index.md"], check=True)
        self.assertFalse(json.loads(self.cfg("docs", "--format", "json"))["home_local"])

    def test_workspace_excludes_match_the_whole_path_from_their_root(self):
        for f in ("docs/index.md", "docs/old/migration.md", "docs/README.md", "docs/sub/README.md"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("<!-- tempo-docs: refreshed 0123456789ab 2026-12-01 -->\n" if f == "docs/index.md" else "x")
        (self.tmp / ".tempo").mkdir()
        (self.tmp / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\ndocs: {paths: [docs], exclude: ['docs/old/*', README.md]}\n"
            "repos:\n  repo: {path: repo}\n")
        rel = lambda: sorted(str(Path(f).relative_to(self.repo)) for f in json.loads(self.cfg("docs", "--format", "json"))["files"])
        everything = ["docs/README.md", "docs/index.md", "docs/old/migration.md", "docs/sub/README.md"]
        self.assertEqual(rel(), everything)  # the workspace's own excludes never reach into the repo's home
        self.write(OLD + "docs:\n  exclude: [README.md, old/*]\n")  # the repo's own still match the path's tail
        self.assertEqual(rel(), ["docs/index.md"])
        for f in ("docs/README.md", "docs/guide.md", "docs/old/plan.md"):  # the workspace's own paths: tails match
            (self.tmp / f).parent.mkdir(parents=True, exist_ok=True)
            (self.tmp / f).write_text("x")
        shared = [f for f in json.loads(self.cfg("docs", "--format", "json"))["files"] if not Path(f).is_relative_to(self.repo)]
        self.assertEqual(shared, [str(self.tmp / "docs" / "guide.md")])

    def test_a_workspace_root_lists_its_shared_docs_without_ref(self):
        (self.tmp / "docs").mkdir()
        (self.tmp / "docs" / "a.md").write_text("x")
        (self.tmp / ".tempo").mkdir()
        (self.tmp / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\ndocs: {paths: [docs]}\nrepos:\n  repo: {path: repo}\n")
        run = lambda *a: subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(self.tmp), "docs", *a],
                                        capture_output=True, text=True, env=self.env)
        out = json.loads(run("--format", "json").stdout)
        self.assertEqual((out["files"], out["home"], out["adr"], out["home_active"]),
                         ([str(self.tmp / "docs" / "a.md")], None, None, False))
        r = run("--ref", "HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a workspace root runs docs without --ref", r.stdout + r.stderr)

    def test_a_docs_block_of_the_wrong_type_is_a_schema_finding(self):
        self.write("version: 1\ndocs: [docs, README.md]\n")
        self.assertIn("docs: ['docs', 'README.md'] is not of type 'object'", self.cfg("check", code=1))
        (self.tmp / ".tempo").mkdir()
        ws = self.tmp / ".tempo" / "workspace.yaml"
        ws.write_text("version: 1\nworkspace: {name: w}\ndefaults: {docs: docs}\nrepos:\n  repo: {path: repo, docs: [x]}\n")
        out = self.cfg("check", ws, code=1)
        self.assertIn("defaults.docs: 'docs' is not of type 'object'", out)
        self.assertIn("repos.repo.docs: ['x'] is not of type 'object'", out)

    def test_docs_adr_per_area_follows_home_and_never_is_the_home(self):
        docs = lambda: json.loads(self.cfg("docs", "--format", "json"))
        for f in ("docs/adr/0001-a.md", "services/api/adr/0001-b.md", "services/api/v2/adr/0001-c.md", "src/x.md"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("x")
        self.write(OLD + 'docs:\n  adr: {services/api: services/api/adr, "*": docs/adr, ./services/api/v2/: services/api/v2/adr}\n')
        self.assertIn("PASS", self.cfg("check"))
        out = docs()
        self.assertEqual((out["adr"], out["adr_areas"]),
                         ("docs/adr", [{"area": "services/api/v2", "adr": "services/api/v2/adr"},
                                       {"area": "services/api", "adr": "services/api/adr"}]))
        self.assertEqual([str(Path(f).relative_to(self.repo)) for f in out["files"]],
                         ["docs/adr/0001-a.md", "services/api/v2/adr/0001-c.md", "services/api/adr/0001-b.md"])
        rows = {r["key"]: r for r in json.loads(self.cfg("keys", "docs.adr", "--format", "json"))}
        self.assertEqual(rows["docs.adr"]["value"]["services/api"], "services/api/adr")
        self.write(OLD + "docs:\n  adr: {services/api: services/api/adr}\n")  # no "*": the default is <home>/adr
        self.assertEqual((docs()["adr"], len(docs()["adr_areas"])), (".tempo/docs/adr", 1))
        self.assertEqual(json.loads(self.cfg("docs", "--format", "json"))["adr_areas"], [{"area": "services/api", "adr": "services/api/adr"}])
        self.write(OLD + "docs:\n  home: notes\n  adr: notes/adr\n")  # an ADR folder inside the home is fine
        self.assertIn("PASS", self.cfg("check"))
        for bad, msg in (("home: docs\n  adr: docs", "docs.adr: 'docs' is the docs home 'docs'"),
                         ("home: docs/project\n  adr: docs", "docs.adr: 'docs' holds the docs home 'docs/project'"),
                         ("home: docs\n  adr: {'*': docs/adr, svc: docs}", "docs.adr: 'docs' is the docs home"),
                         ("adr: {../x: x/adr}", "key '../x' SHALL be a code path prefix inside the repo"),
                         ("adr: {.: x/adr}", "key '.' SHALL be a code path prefix"),
                         ("adr: {a: a/adr, b: ./a/adr}", "share the folder"),
                         ("adr: {a: /abs}", "docs.adr.a: '/abs' SHALL be a folder inside the repo"),
                         ("adr: {a: .}", "docs.adr.a: '.' is the repo root"),
                         ("adr: {}", "docs.adr"), ("adr: {a: 3}", "docs.adr")):
            self.write(OLD + f"docs:\n  {bad}\n")
            self.assertIn(msg, self.cfg("check", code=1), bad)
        # an unset docs.adr follows docs.home: a new home never makes it CHANGED
        self.write(OLD)
        self.cfg("record", "--source", "default", "docs.adr", "docs.home")
        self.write(OLD + "docs:\n  home: notes\n")
        self.cfg("record", "--source", "answered", "docs.home")
        rows = {r["key"]: r for r in json.loads(self.cfg("keys", "docs", "--format", "json"))}
        self.assertEqual((rows["docs.adr"]["value"], rows["docs.adr"]["flag"], rows["docs.home"]["flag"]), (None, "", ""))
        self.assertEqual(docs()["adr"], "notes/adr")
        self.write(OLD + "docs:\n  home: notes\n  adr: decisions\n")  # set by hand: it is the file's value now
        rows = {r["key"]: r for r in json.loads(self.cfg("keys", "docs.adr", "--format", "json"))}
        self.assertEqual((rows["docs.adr"]["value"], rows["docs.adr"]["flag"]), ("decisions", "CHANGED"))

    def test_qa_rejects_unknown_keys(self):
        self.write(OLD + QA.replace("kind: service", "kind: service, port: 5432"))
        self.assertIn("port", self.cfg("check", code=1))
        self.write(OLD + QA.replace("kind: service", "kind: database"))
        self.assertIn("'database' is not one of", self.cfg("check", code=1))

    def test_check_flags_a_dependency_folder_no_setup_line_installs(self):
        """#157: image-resizer/node_modules was in the main checkout, git-ignored, and missing in every worktree."""
        (self.repo / ".gitignore").write_text(".fvm\nnode_modules\nPods\n")
        for pkg in ("image-resizer", "server", "packages/ui", "ios"):
            (self.repo / pkg).mkdir(parents=True, exist_ok=True)
            (self.repo / pkg / ("Podfile" if pkg == "ios" else "package.json")).write_text("{}")
            (self.repo / pkg / ("Pods" if pkg == "ios" else "node_modules") / "x").mkdir(parents=True)
        (self.repo / "docs" / "node_modules" / "x").mkdir(parents=True)  # no package.json beside it: not a dependency folder
        (self.repo / "package.json").write_text('{"workspaces": ["packages/*"]}')
        (self.repo / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        (self.repo / "node_modules" / "x").mkdir(parents=True)

        def deps(setup, link="[app/.fvm]"):
            lines = "".join(f"\n    - {x}" for x in setup) or " []"
            self.write(OLD.replace("link: [app/.fvm]", f"link: {link}\n  setup:{lines}"))
            return [l.split()[1] for l in self.cfg("check").splitlines() if "dependency folder" in l]

        self.assertEqual(deps([]), ["image-resizer/node_modules", "ios/Pods", "node_modules", "packages/ui/node_modules",
                                    "server/node_modules"])
        line = [l for l in self.cfg("check").splitlines() if l.startswith("WARN: image-resizer")][0]
        # image-resizer is no member of the root workspace: the root's lockfile does not speak for it (review of PR 160:
        # `cd image-resizer && npm ci` fails with no lockfile beside its package.json); a member gets the root install
        self.assertIn("add a worktree.setup line that installs it (no lockfile beside it says which package manager it uses), "
                      "or add it to worktree.link", line)
        member = [l for l in self.cfg("check").splitlines() if l.startswith("WARN: packages/ui/node_modules")][0]
        self.assertIn("installs it (`pnpm install --frozen-lockfile`), or add", member)
        (self.repo / "image-resizer" / "package-lock.json").write_text("{}")
        line = [l for l in self.cfg("check").splitlines() if l.startswith("WARN: image-resizer")][0]
        self.assertIn("installs it (`cd image-resizer && npm ci`), or add", line)
        # an install in server covers server only: the root and the workspace members need a root install
        self.assertEqual(deps(["cd server && pnpm install --frozen-lockfile"]),
                         ["image-resizer/node_modules", "ios/Pods", "node_modules", "packages/ui/node_modules"])
        # a root install covers the root and its workspace members; a link or a named folder covers the rest
        self.assertEqual(deps(["pnpm install", "cd server && pnpm install", "cd ios && pod install"]),
                         ["image-resizer/node_modules"])
        self.assertEqual(deps(["pnpm install", "pnpm --dir server install", "cd ios && pod install"],
                              link="[app/.fvm, image-resizer/node_modules]"), [])

    def test_the_install_named_is_the_repo_s_own_and_only_installs_count(self):
        """Review of PR 160: the install named was always `pnpm install` or `uv sync`; `pnpm exec`, `npm run build` and
        `source .venv/bin/activate` counted as installs; a Flutter app's ios/Pods got a warning Flutter makes moot."""
        (self.repo / ".gitignore").write_text(".fvm\nnode_modules\nPods\n.venv\n")
        managers = {"npmapp": ("package-lock.json", "npm ci"), "yarnapp": ("yarn.lock", "yarn install --frozen-lockfile"),
                    "bunapp": ("bun.lockb", "bun install"), "pnpmapp": ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
                    "nolock": (None, None)}
        for pkg, (lock, _) in managers.items():
            (self.repo / pkg / "node_modules" / "x").mkdir(parents=True)
            (self.repo / pkg / "package.json").write_text("{}")
            if lock:
                (self.repo / pkg / lock).write_text("")
        pys = {"uvapp": ("uv.lock", "uv sync"), "pyproj": ("pyproject.toml", "uv sync"),
               "reqs": ("requirements.txt", "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt")}
        for pkg, (f, _) in pys.items():
            (self.repo / pkg / ".venv" / "x").mkdir(parents=True)
            (self.repo / pkg / f).write_text("")
            if pkg == "uvapp":
                (self.repo / pkg / "pyproject.toml").write_text("")
        (self.repo / "native" / "ios" / "Pods" / "x").mkdir(parents=True)
        (self.repo / "native" / "ios" / "Podfile").write_text("")
        (self.repo / "flutterapp" / "ios" / "Pods" / "x").mkdir(parents=True)  # Flutter: no warning
        (self.repo / "flutterapp" / "ios" / "Podfile").write_text("")
        (self.repo / "flutterapp" / "pubspec.yaml").write_text("name: x\n")

        def warns(setup):
            lines = "".join(f"\n    - {x}" for x in setup) or " []"
            self.write(OLD.replace("link: [app/.fvm]", f"link: [app/.fvm]\n  setup:{lines}"))
            return {l.split()[1]: l for l in self.cfg("check").splitlines() if "dependency folder" in l}

        got = warns([])
        expect = {**{f"{p}/node_modules": c for p, (_, c) in managers.items()}, **{f"{p}/.venv": c for p, (_, c) in pys.items()},
                  "native/ios/Pods": "pod install"}
        self.assertEqual(sorted(got), sorted(expect))
        for rel, cmd in expect.items():
            parent = rel.rsplit("/", 1)[0]
            if cmd:
                self.assertIn(f"installs it (`cd {parent} && {cmd}`), or add", got[rel])
            else:
                self.assertIn("installs it (no lockfile beside it says which package manager it uses), or add", got[rel])
        # lines that run a tool but install nothing do not cover a folder
        not_installs = ["cd npmapp && npm run build", "cd pnpmapp && pnpm exec tsc", "cd yarnapp && yarn test",
                        "cd nolock && npm install -g pnpm", "cd nolock && npm i --global x", "cd yarnapp && yarn global add x",
                        "cd uvapp && source .venv/bin/activate", "cd bunapp && bun run x"]
        self.assertEqual(sorted(warns(not_installs)), sorted(expect))
        installs = ["cd npmapp && npm ci", "pnpm --dir pnpmapp install", "cd yarnapp && yarn", "cd bunapp && bun i",
                    "cd nolock && npm install", "cd uvapp && uv sync", "cd pyproj && uv sync",
                    "cd reqs && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt",
                    "cd native/ios && pod install"]
        self.assertEqual(warns(installs), {})

    def test_check_flags_a_link_ignored_only_as_a_folder(self):
        self.write(OLD.replace("link: [app/.fvm]", "link: [app/.fvm, node_modules/]"))
        (self.repo / "node_modules").mkdir()  # the real folder in the checkout matches `node_modules/`; the link would not
        (self.repo / ".gitignore").write_text(".fvm\nnode_modules/\n")
        warns = [l for l in self.cfg("check").splitlines() if l.startswith("WARN")]
        self.assertEqual(warns, ["WARN: worktree.link node_modules: .gitignore ignores it only as a folder (`node_modules/`), "
                                 "so the symlink a worktree gets is not ignored and `git add -A` there stages it; "
                                 "write `node_modules` without the slash"])
        (self.repo / ".gitignore").write_text(".fvm\nnode_modules\n")
        self.assertNotIn("WARN", self.cfg("check"))
        (self.repo / ".gitignore").write_text(".fvm\n")
        self.assertIn("WARN: worktree.link node_modules is not git-ignored", self.cfg("check"))
        (self.repo / "app" / ".gitignore").write_text("/node_modules\n")  # a nested .gitignore counts for a nested link
        self.write(OLD.replace("link: [app/.fvm]", "link: [app/.fvm, app/node_modules]"))
        self.assertEqual([l for l in self.cfg("check").splitlines() if l.startswith("WARN")],
                         [f"WARN: worktree.link app/node_modules: {self.repo / 'app' / 'node_modules'} does not exist, "
                          "so setup has nothing to link there"])
        (self.repo / "app" / "node_modules").mkdir()
        self.assertNotIn("WARN", self.cfg("check"))

    def test_a_worktree_commit_never_holds_a_link_or_copy_whatever_gitignore_says(self):
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.test"]
        self.write(OLD.replace("link: [app/.fvm]", "link: [node_modules, app/.fvm]\n  copy: [.env.local]"))
        for f in ("node_modules/pkg/index.js", "app/.fvm/flutter_sdk", ".env.local"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("x")
        for ignore in ("node_modules/\n.fvm/\n", ""):  # the slash form, then no ignore rule at all
            (self.repo / ".gitignore").write_text(ignore)
            subprocess.run([*git, "-C", str(self.repo), "add", ".gitignore", "app"], check=True)
            subprocess.run([*git, "-C", str(self.repo), "commit", "-qm", "base", "--allow-empty"], check=True)
            wt = self.tmp / f"wt-{len(ignore)}"
            subprocess.run([*git, "-C", str(self.repo), "worktree", "add", "-q", "--detach", str(wt)], check=True)
            for _ in range(2):  # run twice: the exclude lines are written once
                steps = self.cfg("setup", "--worktree", wt)
                subprocess.run(["sh", "-ec", steps], check=True, cwd=self.repo, env=self.env)
            self.assertTrue((wt / "node_modules").is_symlink())
            (wt / "app" / "lib" / "foo.dart").write_text("changed")
            subprocess.run([*git, "-C", str(wt), "add", "-A"], check=True)
            staged = subprocess.run([*git, "-C", str(wt), "diff", "--cached", "--name-only"], capture_output=True,
                                    text=True, check=True).stdout.split()
            self.assertEqual(staged, ["app/lib/foo.dart"])
            exclude = (self.repo / ".git" / "info" / "exclude").read_text().splitlines()
            self.assertEqual([l for l in exclude if not l.startswith("#")], ["/node_modules", "/app/.fvm", "/.env.local"])

    def link_setup(self, link="app/.fvm", fakes=None):
        """A worktree folder, the setup lines for worktree.link [link], and a PATH with `fakes` (name -> sh body) first."""
        self.write(OLD.replace("link: [app/.fvm]", f"link: [{link}]"))
        (self.repo / "app" / ".fvm" / "flutter_sdk").write_text("sdk")
        wt = self.tmp / "wt"
        wt.mkdir(exist_ok=True)
        subprocess.run(["git", "init", "-q", str(wt)], check=True)  # setup asks git for the exclude file
        bin_ = self.tmp / "bin"
        bin_.mkdir(exist_ok=True)
        for name, body in (fakes or {}).items():
            (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
            (bin_ / name).chmod(0o755)
        env = {**self.env, "PATH": f"{bin_}{os.pathsep}{self.env['PATH']}"}
        return wt, self.cfg("setup", "--worktree", wt), env

    def run_setup(self, steps, env, code=0):
        r = subprocess.run(["sh", "-ec", steps], cwd=self.repo, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stderr

    def test_setup_links_verify_and_replace_a_broken_leftover(self):
        self.write(OLD.replace("link: [app/.fvm]", "link: [app/.fvm, node_modules]"))
        steps = self.cfg("setup", "--worktree", self.tmp / "wt")
        links = [l for l in steps.splitlines() if l.startswith("tempo_link() {")]  # one self-contained line per link
        self.assertEqual(len(links), 2)
        self.assertTrue(links[0].endswith(f"; mkdir -p {self.tmp / 'wt' / 'app'} && "
                                          f"tempo_link {self.repo / 'app' / '.fvm'} {self.tmp / 'wt' / 'app' / '.fvm'} || exit 1"))
        self.assertNotIn("ln -sfn", steps)
        wt, steps, env = self.link_setup()
        src, dst = self.repo / "app" / ".fvm", wt / "app" / ".fvm"
        (wt / "app").mkdir()
        dst.symlink_to(".fvm")  # the issue #97 leftover: a link that points at itself
        self.assertEqual(self.run_setup(steps, env), "")
        self.assertTrue(dst.is_symlink())
        self.assertEqual(dst.resolve(), src)
        self.assertEqual(self.run_setup(steps, env), "")  # a rerun keeps the good link
        self.assertEqual(dst.resolve(), src)
        dst.unlink()
        self.assertEqual(self.run_setup(steps.splitlines()[-1], env), "")  # the link line alone, as an agent may run it
        self.assertEqual(dst.resolve(), src)
        dst.unlink()
        dst.mkdir()  # a real folder (an earlier copy): `ln -sfn` would have put a link inside it
        self.assertIn("exists and is not a link or a copy setup made", self.run_setup(steps, env))
        self.assertEqual(list(dst.iterdir()), [])
        dst.rmdir()
        shutil.rmtree(src)  # no source: warn, link nothing
        self.assertIn("does not exist, so", self.run_setup(steps, env))
        self.assertFalse(dst.is_symlink())

    def test_setup_fails_loudly_when_a_link_does_not_resolve(self):
        # ln "succeeds" but leaves a self-pointing link, the way Git Bash can; on macOS or Linux that is an error
        wt, steps, env = self.link_setup(fakes={"ln": 'eval d=\\${$#}; /bin/ln -s "$(basename "$d")" "$d"'})
        err = self.run_setup(steps, env, code=1)
        self.assertIn(f"ERROR: worktree.link: {wt / 'app' / '.fvm'} does not resolve to {self.repo / 'app' / '.fvm'}", err)

    WINDOWS = {"uname": "echo MINGW64_NT-10.0-26100", "cygpath": 'echo "$2"',
               "ln": 'eval d=\\${$#}; /bin/ln -s "$(basename "$d")" "$d"'}  # no symlink permission: a self-pointing link
    # A fake `cmd` that sees its switches the way Git Bash hands them over: MSYS turns `//c` into `/c` and an
    # unescaped `/J` into a path (C:/Program Files/Git/J), which mklink rejects. A junction is a symlink here.
    MSYS_ARGS = ('conv() { case "$1" in //*) printf %s "${1#/}" ;; /*) printf %s "C:/Program Files/Git$1" ;; '
                 '*) printf %s "$1" ;; esac; }; [ "$(conv "$1")" = /c ] || exit 1; ')
    JUNCTION = MSYS_ARGS + ('[ "$2" = mklink ] && [ "$(conv "$3")" = /J ] && exec /bin/ln -s "$5" "$4"; '
                            '[ "$2" = rmdir ] && exec rm -f "$3"; echo "The syntax of the command is incorrect."; exit 1')
    NO_JUNCTION = MSYS_ARGS + 'echo "Local NTFS volumes are required to complete the operation."; exit 1'

    def test_setup_on_windows_falls_back_to_a_junction(self):
        wt, steps, env = self.link_setup(fakes={**self.WINDOWS, "cmd": self.JUNCTION})
        err = self.run_setup(steps, env)
        dst = wt / "app" / ".fvm"
        self.assertIn(f"NOTE: worktree.link: {dst} is a directory junction to {self.repo / 'app' / '.fvm'}", err)
        self.assertEqual(dst.resolve(), self.repo / "app" / ".fvm")
        self.assertIn("mklink //J", steps)
        self.assertIn("cygpath -w", steps)
        self.assertEqual(self.run_setup(steps, env), "")  # a rerun finds the junction resolves and keeps it

    def test_setup_on_windows_copies_when_no_junction_and_fails_when_nothing_works(self):
        wt, steps, env = self.link_setup(fakes={**self.WINDOWS, "cmd": self.NO_JUNCTION})
        dst = wt / "app" / ".fvm"
        err = self.run_setup(steps, env)
        self.assertIn("WARN: worktree.link: copied", err)
        self.assertIn("Local NTFS volumes are required", err)  # mklink's own reason reaches the WARN
        self.assertFalse(dst.is_symlink())
        self.assertEqual((dst / "flutter_sdk").read_text(), "sdk")
        shutil.rmtree(dst)
        (self.repo / ".env.local").write_text("x")  # a file takes no junction: straight to the copy
        wt, steps, env = self.link_setup(link=".env.local", fakes={**self.WINDOWS, "cmd": "exit 1"})
        self.assertIn("WARN: worktree.link: copied", self.run_setup(steps, env))
        self.assertEqual((wt / ".env.local").read_text(), "x")
        (wt / ".env.local").unlink()
        wt, steps, env = self.link_setup(fakes={**self.WINDOWS, "cmd": "exit 1", "cp": "exit 1"})
        self.assertIn("ERROR: worktree.link:", self.run_setup(steps, env, code=1))
        self.assertFalse(os.path.lexists(wt / "app" / ".fvm"))

    def test_setup_on_windows_refreshes_a_fallback_copy_and_links_once_it_can(self):
        wt, steps, env = self.link_setup(fakes={**self.WINDOWS, "cmd": self.NO_JUNCTION})
        src, dst = self.repo / "app" / ".fvm", wt / "app" / ".fvm"
        self.run_setup(steps, env)
        (src / "flutter_sdk").write_text("sdk 2")  # the SDK moves on: a rerun refreshes the copy
        self.assertIn("WARN: worktree.link: copied", self.run_setup(steps, env))
        self.assertEqual((dst / "flutter_sdk").read_text(), "sdk 2")
        self.assertEqual(sorted(p.name for p in dst.iterdir()), ["flutter_sdk"])  # the mark is not in the folder
        (self.tmp / "bin" / "cmd").write_text(f"#!/bin/sh\n{self.JUNCTION}\n")  # junctions work now
        self.assertIn("directory junction", self.run_setup(steps, env))
        self.assertEqual(dst.resolve(), src)
        (self.tmp / "bin" / "cmd").write_text(f"#!/bin/sh\n{self.NO_JUNCTION}\n")
        (self.repo / ".env.local").write_text("a=1")  # a file: the copy is marked the same way
        wt, steps, env = self.link_setup(link=".env.local", fakes={**self.WINDOWS, "cmd": self.NO_JUNCTION})
        self.run_setup(steps, env)
        (self.repo / ".env.local").write_text("a=2")
        self.run_setup(steps, env)
        self.assertEqual((wt / ".env.local").read_text(), "a=2")
        (self.tmp / "bin" / "ln").unlink()  # Developer Mode on: ln -s works
        self.assertEqual(self.run_setup(steps, env), "")
        self.assertTrue((wt / ".env.local").is_symlink())
        (wt / ".env.local").unlink()
        (wt / ".env.local").write_text("mine")  # a file setup did not copy stays
        self.assertIn("exists and is not a link or a copy setup made", self.run_setup(steps, env))
        self.assertEqual((wt / ".env.local").read_text(), "mine")

    def test_setup_copy_refreshes_on_a_rerun_and_never_nests(self):
        self.write(OLD.replace("link: [app/.fvm]", "copy: [app/.fvm, .env.local]"))
        (self.repo / "app" / ".fvm" / "flutter_sdk").write_text("v1")
        (self.repo / ".env.local").write_text("a=1")
        wt = self.tmp / "wt"
        wt.mkdir()
        subprocess.run(["git", "init", "-q", str(wt)], check=True)
        steps = self.cfg("setup", "--worktree", wt)
        subprocess.run(["sh", "-ec", steps], check=True, cwd=self.repo, env=self.env)
        (self.repo / "app" / ".fvm" / "flutter_sdk").write_text("v2")
        (self.repo / ".env.local").write_text("a=2")
        subprocess.run(["sh", "-ec", steps], check=True, cwd=self.repo, env=self.env)  # the rerun
        self.assertEqual(sorted(p.name for p in (wt / "app" / ".fvm").iterdir()), ["flutter_sdk"])  # no .fvm/.fvm
        self.assertEqual((wt / "app" / ".fvm" / "flutter_sdk").read_text(), "v2")
        self.assertEqual((wt / ".env.local").read_text(), "a=2")
        shutil.rmtree(wt / "app" / ".fvm")
        (wt / "app" / ".fvm").symlink_to(self.repo / "app" / ".fvm")  # was a link before the config made it a copy
        subprocess.run(["sh", "-ec", steps], check=True, cwd=self.repo, env=self.env)
        self.assertFalse((wt / "app" / ".fvm").is_symlink())
        self.assertEqual(sorted(p.name for p in (self.repo / "app" / ".fvm").iterdir()), ["flutter_sdk"])

    def test_setup_fills_a_sparse_worktree_and_its_submodules(self):
        git = lambda *a, cwd=self.repo: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                                                        "-c", "protocol.file.allow=always", *a], cwd=cwd, check=True,
                                                       capture_output=True, text=True)
        sub = self.tmp / "sub"
        sub.mkdir()
        git("init", "-q", cwd=sub)
        (sub / "lib.txt").write_text("sub\n")
        git("add", "lib.txt", cwd=sub)
        git("commit", "-q", "-m", "sub", cwd=sub)
        (self.repo / "other").mkdir()
        (self.repo / "other" / "x.txt").write_text("x\n")
        git("add", "app", "other", ".gitignore")
        git("submodule", "add", "-q", str(sub), "libs/sub")
        git("commit", "-q", "-m", "base")
        self.assertNotIn("sparse-checkout", self.cfg("check"))
        self.assertNotIn("sparse-checkout", self.cfg("setup", "--worktree", self.tmp / "wt0"))
        git("sparse-checkout", "set", "app")
        self.assertFalse((self.repo / "other" / "x.txt").exists())
        self.assertIn("WARN: the checkout uses sparse-checkout", self.cfg("check"))
        wt = self.tmp / "wt"
        git("worktree", "add", "-q", "--detach", str(wt), "HEAD")
        steps = self.cfg("setup", "--worktree", wt).splitlines()
        sparse = next(i for i, l in enumerate(steps) if "sparse-checkout disable" in l)
        subs = next(i for i, l in enumerate(steps) if "submodule update --init --recursive" in l)
        self.assertIn("info/exclude", steps[0])  # the exclude line stays first
        self.assertLess(0, sparse)
        self.assertLess(sparse, subs)
        env = {**self.env, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always"}
        subprocess.run(["sh", "-ec", "\n".join(steps)], check=True, cwd=self.repo, env=env, capture_output=True)
        self.assertEqual((wt / "other" / "x.txt").read_text(), "x\n")
        self.assertEqual((wt / "libs" / "sub" / "lib.txt").read_text(), "sub\n")

    def test_setup_and_teardown_print_forward_slash_paths_for_windows_paths(self):
        # On native Windows the repo and worktree are WindowsPaths; Git Bash wants C:/... in the script, not C:\...
        helper = self.tmp / "win_paths.py"
        helper.write_text(
            "# /// script\n# dependencies = [\"pyyaml>=6\", \"jsonschema>=4.18\"]\n# ///\n"
            "import importlib.util, json, sys\nfrom pathlib import PureWindowsPath as W\n"
            "spec = importlib.util.spec_from_file_location('tc', sys.argv[1])\n"
            "tc = importlib.util.module_from_spec(spec); spec.loader.exec_module(tc)\n"
            "cfg = {'worktree': {'link': ['app/.fvm'], 'copy': ['.env.local'], 'setup': ['make'], 'teardown': ['make clean']}}\n"
            "print('\\n'.join(tc.setup_steps(cfg, W(r'C:\\POD1UM\\ws'), W(r'C:\\POD1UM\\ws\\.tempo\\worktrees\\T-1-wo-01'))))\n"
            "print('\\n'.join(tc.teardown_steps(cfg, W(r'C:\\POD1UM\\ws\\.tempo\\worktrees\\T-1-wo-01'))))\n")
        r = subprocess.run([*RUN, str(helper), str(CONFIG / "scripts" / "tempo_config.py")], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("C:\\", r.stdout)
        self.assertNotIn("\\POD1UM", r.stdout)
        wt = "C:/POD1UM/ws/.tempo/worktrees/T-1-wo-01"
        for want in (f"git -C {wt} rev-parse", f"C:/POD1UM/ws/.env.local", f"{wt}/.env.local",
                     f"tempo_link C:/POD1UM/ws/app/.fvm {wt}/app/.fvm", f"mkdir -p {wt}/app &&", f"(cd {wt} && make)",
                     f"(cd {wt} && make clean)"):
            self.assertIn(want, r.stdout)

    def test_init_covers_every_schema_key_in_its_table(self):
        keys = [r["key"] for r in json.loads(self.cfg("keys", "--format", "json"))]
        rows = {}
        for line in (CONFIG.parents[1] / "commands" / "init.md").read_text().splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if line.startswith("| `") and len(cells) == 4:
                rows[cells[0].strip("`")] = cells[1:3]
        self.assertEqual(sorted(set(keys) - set(rows)), [], "schema keys /tempo:init's table lacks")
        self.assertEqual(sorted(set(rows) - set(keys)), [], "table rows that are not schema keys")
        areas = {"commands", "git", "pr", "ci", "task", "style", "machine", "worktree", "docs", "qa"}
        for key, (area, how) in rows.items():
            self.assertIn(area, areas, key)
            self.assertIn(how, {"infer", "ask", "default"}, key)
        self.assertIn("limits.heavy_slots", keys)
        self.assertNotIn("version", keys)
        for key in ("state.db.backend", "state.db.location", "state.db.password_env"):
            self.assertEqual(rows.get(key, [None])[0], "machine", key)

    def test_keys_name_the_file_and_record_keeps_a_rerun_unchanged(self):
        local = self.repo / ".tempo" / "config.local.yaml"
        local.write_text("limits:\n  max_parallel_builders: 1\n")
        rows = {r["key"]: r for r in json.loads(self.cfg("keys", "--format", "json"))}
        self.assertEqual((rows["git.base_branch"]["value"], rows["git.base_branch"]["file"]), ("develop", "config"))
        self.assertEqual((rows["limits.max_parallel_builders"]["value"], rows["limits.max_parallel_builders"]["file"]), (1, "local"))
        self.assertEqual(rows["limits.qa_rounds"]["file"], "default")
        self.assertEqual(rows["docs.rules"]["file"], "default")
        self.assertEqual({r["flag"] for r in rows.values()}, {"UNRECORDED"})
        self.cfg("keys", "limits.qa", code=1)  # a prefix matches whole parts: limits.qa is not limits.qa_rounds
        self.assertEqual(len(self.cfg("keys", "pr", "distill").splitlines()), 17)
        self.assertEqual(self.cfg("keys", "limits.qa_rounds"), "limits.qa_rounds\t3\tdefault\t-\tUNRECORDED\n")
        self.cfg("keys", "nothing", code=1)

        self.assertEqual(self.cfg("record", "--source", "detected", "git.base_branch", "task.tracker"),
                         'RECORDED: git.base_branch = "develop" (detected)\nRECORDED: task.tracker = "github" (detected)\n')
        self.cfg("record", "--source", "guess", "--note", "two branches", "task.ticket_pattern")
        self.cfg("record", "--source", "machine", "limits.max_parallel_builders")
        answers = self.repo / ".tempo" / "init-answers.yaml"
        before = answers.read_text()
        self.assertEqual(self.cfg("record", "--source", "detected", "git.base_branch"), "UNCHANGED: git.base_branch (detected)\n")
        self.assertEqual(answers.read_text(), before)  # a rerun that changes nothing writes nothing
        self.assertIn("RECORDED", self.cfg("record", "--source", "answered", "git.base_branch"))  # a new source is a change
        self.cfg("record", "--source", "detected", "git.base_branch")
        self.assertIn("not a config key: pr.no_such_key", self.cfg("record", "--source", "answered", "pr.no_such_key", code=1))

        self.write(OLD.replace("base_branch: develop", "base_branch: main"))  # the code moved on: the record is stale
        flags = {r["key"]: (r["flag"], r["source"], r["note"]) for r in json.loads(self.cfg("keys", "--format", "json"))}
        self.assertEqual(flags["git.base_branch"], ("CHANGED", "detected", ""))
        self.assertEqual(flags["task.tracker"], ("", "detected", ""))
        self.assertEqual(flags["task.ticket_pattern"], ("GUESS", "guess", "two branches"))
        self.assertEqual(flags["limits.max_parallel_builders"][0], "")
        self.assertIn("PASS", self.cfg("check"))

    def test_machine_suggests_keys_the_local_file_accepts(self):
        out = self.cfg("machine")
        self.assertTrue(out.startswith("MACHINE: "), out)
        self.assertIn("TEST_WORKERS: ", out)
        doc = json.loads(self.cfg("machine", "--format", "json"))
        self.assertGreaterEqual(doc["machine"]["cpus"], 1)
        self.assertTrue({"max_parallel_builders", "max_parallel_children", "heavy_slots"} <= set(doc["limits"]))
        self.assertGreaterEqual(doc["test_workers"], 1)
        lines = "".join(f"  {k}: {v}\n" for k, v in doc["limits"].items())
        (self.repo / ".tempo" / "config.local.yaml").write_text("limits:\n" + lines)
        self.assertIn("PASS", self.cfg("check"))
        self.assertEqual(json.loads(self.cfg("resolve"))["config"]["limits"]["heavy_slots"], doc["limits"]["heavy_slots"])

    def test_machine_keeps_children_times_builders_within_the_machine(self):
        helper = self.tmp / "suggest.py"
        helper.write_text(
            "# /// script\n# dependencies = [\"pyyaml>=6\", \"jsonschema>=4.18\"]\n# ///\n"
            "import importlib.util, json, sys\n"
            "spec = importlib.util.spec_from_file_location('tc', sys.argv[1])\n"
            "tc = importlib.util.module_from_spec(spec); spec.loader.exec_module(tc)\n"
            "for cpus, mb in ((8, 16384), (24, 65536), (64, 262144), (2, None)):\n"
            "    l = tc.machine_suggest({'cpus': cpus, 'memory_mb': mb, 'free_mb': None, 'load1': None})['limits']\n"
            "    print(json.dumps([l['max_parallel_builders'], l['max_parallel_children']]))\n")
        r = subprocess.run([*RUN, str(helper), str(CONFIG / "scripts" / "tempo_config.py")], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # 8 CPUs hold 2 builders, 24 CPUs and 64 GB hold 8 (4 x 2), 64 CPUs and 256 GB 21 (4 x 4 at most)
        self.assertEqual([json.loads(x) for x in r.stdout.splitlines()], [[2, 1], [4, 2], [4, 4], [1, 1]])

    def test_machine_reads_memory_on_windows(self):
        """#143: a simulated Windows: GlobalMemoryStatusEx gives total and free memory, and there is no load average."""
        helper = self.tmp / "windows.py"
        helper.write_text(
            "# /// script\n# dependencies = [\"pyyaml>=6\", \"jsonschema>=4.18\"]\n# ///\n"
            "import ctypes, importlib.util, json, os, sys\n"
            "spec = importlib.util.spec_from_file_location('tc', sys.argv[1])\n"
            "tc = importlib.util.module_from_spec(spec); spec.loader.exec_module(tc)\n"
            "class K:\n"
            "    def GlobalMemoryStatusEx(self, ref):\n"
            "        ref._obj.total, ref._obj.avail = 16 * 2 ** 30, 3 * 2 ** 30\n"
            "        return 1\n"
            "ctypes.WinDLL = lambda name: K()\n"
            "sys.platform = 'win32'\n"
            "del os.getloadavg\n"
            "f = tc.machine_facts()\n"
            "print(json.dumps([f['memory_mb'], f['free_mb'], f['load1'], tc.machine_suggest(f)]))\n")
        r = subprocess.run([*RUN, str(helper), str(CONFIG / "scripts" / "tempo_config.py")], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        total, free, load, sug = json.loads(r.stdout)
        self.assertEqual((total, free, load), (16384, 3072, None))
        self.assertEqual(sug["limits"]["heavy_min_free_mb"], 1024)
        self.assertTrue(any("no load average" in n for n in sug["notes"]), sug["notes"])

    def exclude_of(self, repo):
        return Path(subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                   capture_output=True, text=True, check=True).stdout.strip()) / "info" / "exclude"

    def run_exclude(self, repo, code=0):
        r = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(repo), "exclude"],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def test_exclude_adds_tempo_once(self):
        f = self.exclude_of(self.repo)
        self.assertEqual(self.run_exclude(self.repo), f"EXCLUDE: ADDED {f}\n")
        self.assertEqual(self.run_exclude(self.repo), f"EXCLUDE: PRESENT {f}\n")
        self.assertEqual(self.run_exclude(self.repo), f"EXCLUDE: PRESENT {f}\n")
        self.assertEqual(f.read_text().splitlines().count(".tempo/"), 1)

    def test_exclude_handles_odd_files(self):
        f = self.exclude_of(self.repo)
        f.parent.mkdir(parents=True, exist_ok=True)
        for before, out, after in (
                ("*.log", "ADDED", "*.log\n.tempo/\n"),
                ("*.log\r\n", "ADDED", "*.log\r\n.tempo/\n"),
                ("", "ADDED", ".tempo/\n"),
                (".tempo/", "PRESENT", ".tempo/"),
                (".tempo/\r\n", "PRESENT", ".tempo/\r\n"),
                ("/.tempo/\n", "PRESENT", "/.tempo/\n"),
                ("a\n.tempo", "PRESENT", "a\n.tempo"),
                ("/.tempo\r\n", "PRESENT", "/.tempo\r\n"),
                (".tempo/\n.tempo/\n", "PRESENT", ".tempo/\n.tempo/\n")):
            f.write_bytes(before.encode())
            self.assertEqual(self.run_exclude(self.repo), f"EXCLUDE: {out} {f}\n", repr(before))
            self.assertEqual(f.read_bytes(), after.encode(), repr(before))

    def test_exclude_from_a_linked_worktree(self):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"],
                       check=True)
        wt = self.tmp / "wt"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", str(wt)], check=True)
        f = self.exclude_of(self.repo)
        self.assertEqual(self.run_exclude(wt), f"EXCLUDE: ADDED {f}\n")
        self.assertEqual(f.read_text().splitlines().count(".tempo/"), 1)

    def test_exclude_needs_no_valid_config(self):
        self.write("not: [valid")
        f = self.exclude_of(self.repo)
        self.assertEqual(self.run_exclude(self.repo), f"EXCLUDE: ADDED {f}\n")
        (self.repo / ".tempo" / "config.yaml").unlink()
        self.assertEqual(self.run_exclude(self.repo), f"EXCLUDE: PRESENT {f}\n")

    def test_exclude_outside_git_fails(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        out = self.run_exclude(plain, code=1)
        self.assertTrue(out.startswith("EXCLUDE: FAILED "), out)
        self.assertEqual(list(plain.rglob("*")), [])

    def test_the_exclude_step_is_a_command_in_every_caller(self):
        root = CONFIG.parent.parent
        old = ("is listed in `.git/info/exclude`", "is in `.git/info/exclude`", "in `.git/info/exclude` (`git rev-parse")
        for rel in ("skills/orchestrator/SKILL.md", "commands/init.md", "skills/config/SKILL.md", "docs/config.md",
                    "skills/docs/SKILL.md", "commands/docs.md"):
            text = (root / rel).read_text(encoding="utf-8")
            self.assertRegex(text, r"<cfg> (--repo <repo> )?exclude|tempo_config\.py[^\n]* exclude", rel)
            for o in old:
                self.assertNotIn(o, text, rel)



NOTIFY_VARS = ("TEMPO_PUSHOVER_USER_KEY", "TEMPO_PUSHOVER_APP_TOKEN", "TEMPO_SLACK_WEBHOOK_URL",
               "TEMPO_SLACK_BOT_TOKEN", "TEMPO_SLACK_CHANNEL")
SECRETS = ("pushover.user_key", "pushover.app_token", "slack.webhook_url", "slack.bot_token")


@unittest.skipIf(SKIP, SKIP)
class Notify(unittest.TestCase):
    """The notify: section, the user notify file, notify-settings, the committed-secret check and redaction.
    Fake secrets only; TEMPO_NOTIFY_FILE always points into the test's temp folder."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-notify-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        (self.repo / ".tempo").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.nfile = self.tmp / "notify.yaml"
        self.env = {k: v for k, v in os.environ.items() if k not in NOTIFY_VARS}
        self.env.update({"TEMPO_CACHE": str(self.tmp / "cache"), "TMPDIR": str(self.tmp),
                         "TEMPO_NOTIFY_FILE": str(self.nfile), "XDG_CONFIG_HOME": str(self.tmp / "xdg")})
        self.write("version: 1\n")

    def write(self, text, name="config.yaml"):
        (self.repo / ".tempo" / name).write_text(text)

    def run_cfg(self, *args, env=None, repo=True, cwd=None):
        argv = []
        if repo:
            argv += ["--repo", str(self.repo)]
        argv += [*map(str, args)]
        e = {**self.env, **(env or {})}
        if _TC is not None:
            return _inproc.run_main(_TC.main, argv, env=e, cwd=cwd)
        return subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), *argv],
                              capture_output=True, text=True, env=e, cwd=cwd)

    def ok(self, *args, **kw):
        r = self.run_cfg(*args, **kw)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def settings(self, *args, **kw):
        return json.loads(self.ok("notify-settings", *args, **kw))

    def test_defaults_validate(self):
        self.assertIn("PASS: ", self.ok("check"))
        s = self.settings()
        n = s["notify"]
        self.assertEqual((n["enabled"], n["tick_minutes"], n["quiet_hours"], n["stale_after_days"]), (True, 5, None, 3))
        self.assertEqual(n["desktop"], {"enabled": True})
        self.assertEqual(n["session_hold_minutes"], 10)
        self.assertEqual(n["pushover"], {"enabled": True, "user_key": None, "app_token": None, "priority": 0, "sound": None,
                                         "emergency_after_minutes": None, "emergency_retry_seconds": 300,
                                         "emergency_expire_seconds": 3600})
        self.assertEqual(n["slack"], {"enabled": True, "destination": None, "webhook_url": None, "bot_token": None, "channel": None, "mention": None})
        self.assertEqual(n["kinds"], {"question": {"alert": True, "ladder": [15, 60, 240]},
                                      "external": {"alert": True, "ladder": [240]}, "pause": {"alert": False, "ladder": []}})
        self.assertEqual(n["fleet"], {"remote_statuses": ["BLOCKED", "STALLED", "FAILED"]})
        self.assertEqual(s["sources"], {})
        self.assertEqual(s["warnings"], [])
        self.write("version: 1\nnotify:\n  quiet_hours: {start: '22:00', end: '07:00'}\n  tick_minutes: 10\n"
                   "  kinds: {question: {ladder: [5]}}\n  slack: {channel: C0X}\nfleet:\n  notify: false\n")
        self.assertIn("PASS: ", self.ok("check"))
        # the shipped template and a repo file with every layer accept it
        self.assertIn("PASS: ", self.ok("check", CONFIG / "templates" / "config.yaml"))
        for bad in ("tick_minutes: 0", "quiet_hours: {start: '25:00', end: '07:00'}", "bogus: 1", "pushover: {priority: 3}",
                    "pushover: {emergency_retry_seconds: 10}", "pushover: {emergency_expire_seconds: 20000}",
                    "kinds: {question: {ladder: [0]}}", "kinds: {other: {alert: true}}", "fleet: {remote_statuses: [LOST]}",
                    "stale_after_days: 0", "session_hold_minutes: -1", "session_hold_minutes: 1.5"):
            self.write(f"version: 1\nnotify:\n  {bad}\n")
            r = self.run_cfg("check")
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("notify", r.stdout, bad)
        self.write("version: 1\nfleet:\n  notify: sometimes\n")  # fleet.notify stays a boolean
        self.assertEqual(self.run_cfg("check").returncode, 1)

    def test_a_literal_secret_in_a_committed_file_fails_check(self):
        cfg = self.repo / ".tempo" / "config.yaml"
        for key, block in (("pushover.app_token", "pushover: {app_token: aQA}"), ("pushover.user_key", "pushover: {user_key: uQA}"),
                           ("slack.webhook_url", "slack: {webhook_url: 'https://hooks.example/x'}"),
                           ("slack.bot_token", "slack: {bot_token: xoxb-QA}")):
            self.write(f"version: 1\nnotify:\n  {block}\n")
            r = self.run_cfg("check")
            self.assertEqual(r.returncode, 1, key)
            where = (".tempo/config.local.yaml, or a named destination in ~/.config/tempo/notify.yaml "
                     "(`${env:NAME}` allowed there)" if key.startswith("slack.") else
                     "~/.config/tempo/notify.yaml, .tempo/config.local.yaml or an env var")
            self.assertIn(f"{cfg}: notify.{key}: a secret in a committed file; put it in {where}", r.stdout)
            self.assertNotIn("aQA", r.stdout + r.stderr)
        self.write("version: 1\nnotify:\n  pushover: {app_token: '${env:QA_TOKEN}'}\n")
        self.assertIn("PASS: ", self.ok("check", env={"QA_TOKEN": "aQA"}))
        r = self.run_cfg("check")  # QA_TOKEN unset: 2.1 still fails check
        self.assertEqual(r.returncode, 1)
        self.assertIn("QA_TOKEN", r.stdout)
        # the machine file takes a literal
        self.write("version: 1\n")
        self.write("notify:\n  pushover: {app_token: aQA}\n", "config.local.yaml")
        self.assertIn("PASS: ", self.ok("check"))
        # the workspace file is committed too, in defaults: and in a repo entry
        ws = self.tmp / "ws"
        (ws / ".tempo").mkdir(parents=True)
        (ws / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\ndefaults:\n  notify:\n    slack: {bot_token: xoxb-QA}\nrepos: {}\n")
        r = self.run_cfg("check", ws / ".tempo" / "workspace.yaml", repo=False)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"workspace.yaml: notify.slack.bot_token: a secret in a committed file", r.stdout)

    def test_resolve_redacts_secrets(self):
        self.write("version: 1\nnotify:\n  pushover: {app_token: '${env:QA_TOKEN}'}\n")
        for fmt in ("json", "yaml"):
            out = self.ok("resolve", "--format", fmt, env={"QA_TOKEN": "aQA"})
            self.assertNotIn("aQA", out)
        doc = json.loads(self.ok("resolve", "--format", "json", env={"QA_TOKEN": "aQA"}))
        self.assertEqual(doc["config"]["notify"]["pushover"]["app_token"], "<set>")
        self.assertIsNone(doc["config"]["notify"]["pushover"]["user_key"])
        # keys and record never carry a secret either
        rows = {r["key"]: r for r in json.loads(self.ok("keys", "notify.pushover", "--format", "json", env={"QA_TOKEN": "aQA"}))}
        self.assertEqual(rows["notify.pushover.app_token"]["value"], "<set>")
        self.ok("record", "--source", "default", "notify.pushover.app_token", env={"QA_TOKEN": "aQA"})
        self.assertNotIn("aQA", (self.repo / ".tempo" / "init-answers.yaml").read_text())

    def test_layer_order_user_file_local_file_env(self):
        self.write("version: 1\nnotify:\n  tick_minutes: 7\n")
        self.assertEqual(self.settings()["notify"]["tick_minutes"], 7)
        self.nfile.write_text("tick_minutes: 9\npushover:\n  app_token: aQA\n")
        self.nfile.chmod(0o600)
        s = self.settings()
        self.assertEqual(s["notify"]["tick_minutes"], 9)
        self.assertEqual(s["files"][-1], str(self.nfile))
        self.write("notify:\n  tick_minutes: 11\n", "config.local.yaml")
        s = self.settings()
        self.assertEqual(s["notify"]["tick_minutes"], 11)
        self.assertEqual(s["files"][-2:], [str(self.nfile), str(self.repo / ".tempo" / "config.local.yaml")])
        s = self.settings(env={"TEMPO_PUSHOVER_USER_KEY": "uE"})
        self.assertEqual(s["notify"]["pushover"]["user_key"], "<set>")
        self.assertEqual(s["notify"]["pushover"]["app_token"], "<set>")
        self.assertNotIn("aQA", json.dumps(s))
        # the Pushover env vars land on their keys, over every file; the Slack ones are not read
        env = {"TEMPO_PUSHOVER_USER_KEY": "uE", "TEMPO_PUSHOVER_APP_TOKEN": "aE", "TEMPO_SLACK_WEBHOOK_URL": "wE",
               "TEMPO_SLACK_BOT_TOKEN": "bE", "TEMPO_SLACK_CHANNEL": "C0ENV"}
        r = self.run_cfg("notify-settings", "--reveal", env=env)
        n = json.loads(r.stdout)["notify"]
        self.assertEqual((n["pushover"]["user_key"], n["pushover"]["app_token"]), ("uE", "aE"))
        self.assertEqual((n["slack"]["webhook_url"], n["slack"]["bot_token"], n["slack"]["channel"]), (None, None, None))
        # the repo's resolve and the other commands read the same layers
        doc = json.loads(self.ok("resolve", env={"TEMPO_PUSHOVER_USER_KEY": "uE"}))
        self.assertEqual(doc["config"]["notify"]["pushover"]["user_key"], "<set>")
        # a missing file adds nothing
        self.nfile.unlink()
        s = self.settings()
        self.assertNotIn(str(self.nfile), s["files"])
        self.assertEqual(s["notify"]["tick_minutes"], 11)
        # an empty env var is no override
        self.assertIsNone(self.settings(env={"TEMPO_PUSHOVER_USER_KEY": ""})["notify"]["pushover"]["user_key"])
        # the file location: XDG_CONFIG_HOME, then the home folder, when TEMPO_NOTIFY_FILE is absent
        env = {k: v for k, v in self.env.items() if k != "TEMPO_NOTIFY_FILE"}
        (self.tmp / "xdg" / "tempo").mkdir(parents=True)
        (self.tmp / "xdg" / "tempo" / "notify.yaml").write_text("tick_minutes: 13\n")
        self.write("version: 1\n", "config.local.yaml")
        r = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(self.repo), "notify-settings"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(json.loads(r.stdout)["notify"]["tick_minutes"], 13, r.stderr)

    def test_no_repo_merges_defaults_user_file_and_env_only(self):
        self.nfile.write_text("tick_minutes: 13\nslack_destinations:\n  acme: {channel: C0USER}\n")
        self.nfile.chmod(0o600)
        bare = self.tmp / "bare"
        bare.mkdir()
        r = self.run_cfg("notify-settings", repo=False, cwd=bare, env={"TEMPO_PUSHOVER_USER_KEY": "uQA"})
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(r.stdout)
        self.assertEqual(s["notify"]["tick_minutes"], 13)
        self.assertIsNone(s["notify"]["slack"]["channel"])  # a destination reaches no folder that names none
        self.assertEqual(s["notify"]["pushover"]["user_key"], "<set>")
        self.assertNotIn("uQA", r.stdout)
        self.assertEqual(s["files"][-1], str(self.nfile))
        self.assertIsNone(s["project"])

    def test_user_file_errors_name_file_and_key(self):
        for text, key in (("tick_minutes: 0\n", "tick_minutes"), ("pushover:\n  priority: 9\n", "pushover.priority"),
                          ("slack:\n  chanel: C0\n", "chanel"), ("bogus: 1\n", "bogus")):
            self.nfile.write_text(text)
            r = self.run_cfg("notify-settings")
            self.assertEqual(r.returncode, 1, text)
            self.assertIn(str(self.nfile), r.stderr + r.stdout)
            self.assertIn(key, r.stderr + r.stdout)
        self.nfile.write_text("notify:\n  tick_minutes: 5\n")  # no wrapper in this file
        self.assertEqual(self.run_cfg("notify-settings").returncode, 1)
        self.nfile.write_text("pushover:\n  app_token: '${env:QA_NOPE}'\n")
        r = self.run_cfg("notify-settings")
        self.assertEqual(r.returncode, 1)
        self.assertIn(str(self.nfile), r.stderr)
        self.assertIn("pushover.app_token", r.stderr)
        self.assertIn("QA_NOPE", r.stderr)
        self.nfile.write_text("")  # an empty file is no error
        self.assertEqual(self.run_cfg("notify-settings").returncode, 0)

    BAD_FILES = (("quiet_hours: {start: '22:00', end: '7:00'}\n", "quiet_hours"),
                 ("slack: [unclosed\n", "not valid YAML"),
                 ("pushover:\n  app_token: '${env:TEMPO_QA_UNSET}'\n", "pushover.app_token"))

    def _usual(self):
        self.write("version: 1\ncommands:\n  test: make test\n  test_one: make test-one {tests}\n  run_app: make run\n")
        return {c: self.run_cfg(*c) for c in (("qa",), ("cmd", "test_one"), ("bars",))}

    def test_a_bad_user_file_fails_check_and_notify_settings_only(self):
        base = self._usual()
        for c, r in base.items():
            self.assertEqual(r.returncode, 0, (c, r.stderr))
        for text, key in self.BAD_FILES:  # resolve is in test_resolve_leaves_a_bad_user_file_out
            self.nfile.write_text(text)
            for cmd in (("check",), ("notify-settings",)):
                r = self.run_cfg(*cmd)
                self.assertEqual(r.returncode, 1, (text, cmd, r.stdout, r.stderr))
                self.assertIn(str(self.nfile), r.stdout + r.stderr)
                self.assertIn(key, r.stdout + r.stderr)
            self.assertIn(str(self.nfile), self.run_cfg("notify-settings").stderr)  # notify-settings writes its errors to stderr
            for c, was in base.items():
                r = self.run_cfg(*c)
                self.assertEqual(r.returncode, was.returncode, (text, c, r.stdout, r.stderr))
                self.assertEqual(r.stdout, was.stdout, (text, c))
                warn = [l for l in r.stderr.splitlines() if l.startswith("WARN: ") and str(self.nfile) in l]
                self.assertEqual(len(warn), 1, (text, c, r.stderr))
                self.assertIn(key, warn[0])
                self.assertTrue(warn[0].endswith("; the notify file is ignored until fixed (tempo_config.py check)"), warn[0])
        self.nfile.write_text("slack:\n  channel: C0OK\n")  # fixed: no warning, no failure
        self.assertEqual(self.run_cfg("qa").stderr, "")
        self.assertEqual(self.run_cfg("check").returncode, 0)

    def test_an_unset_env_ref_in_the_user_file_fails_check_only(self):
        base = self._usual()
        self.nfile.write_text("pushover:\n  app_token: '${env:TEMPO_QA_UNSET}'\ntick_minutes: 99\n")
        self.assertEqual(self.run_cfg("check").returncode, 1)
        r = self.run_cfg("bars")
        self.assertEqual((r.returncode, r.stdout), (base[("bars",)].returncode, base[("bars",)].stdout))
        # the layer is left out whole: nothing of it reaches a command that runs on, and no source is named
        for text, _ in self.BAD_FILES:
            self.nfile.write_text(text + "tick_minutes: 99\n" if text.startswith("pushover") else text)
            r = self.run_cfg("keys", "notify.tick_minutes", "--format", "json")
            self.assertEqual(r.returncode, 0, r.stderr)
            row = json.loads(r.stdout)[0]
            self.assertEqual(row["value"], 5)
            self.assertEqual(row["file"], "default")  # only the default sets it
        # with the variable set, the same file passes
        self.nfile.write_text("pushover:\n  app_token: '${env:TEMPO_QA_UNSET}'\n")
        self.assertEqual(self.run_cfg("check", env={"TEMPO_QA_UNSET": "aQA"}).returncode, 0)

    def test_resolve_leaves_a_bad_user_file_out(self):
        self.write("version: 1\nlanguage: pt-BR\n")
        good = json.loads(self.ok("resolve", "--format", "json"))["config"]
        for text, key in self.BAD_FILES:
            self.nfile.write_text(text + ("tick_minutes: 99\n" if text.startswith("pushover") else ""))
            r = self.run_cfg("resolve", "--format", "json")
            self.assertEqual(r.returncode, 0, (text, r.stdout, r.stderr))
            cfg = json.loads(r.stdout)["config"]
            self.assertEqual(cfg["language"], "pt-BR")
            self.assertEqual(cfg["notify"], good["notify"], text)  # nothing of the file's values
            warn = [l for l in r.stderr.splitlines() if l.startswith("WARN: ") and str(self.nfile) in l]
            self.assertEqual(len(warn), 1, (text, r.stderr))
            self.assertIn(key, warn[0])
            self.assertTrue(warn[0].endswith("; the notify file is ignored until fixed (tempo_config.py check)"))
            for cmd in (("check",), ("notify-settings",)):
                self.assertEqual(self.run_cfg(*cmd).returncode, 1, (text, cmd))

    def test_a_task_run_resolves_its_config_with_a_bad_user_file(self):
        main = self.tmp / "main"
        main.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", str(main), *a], check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        git("worktree", "add", "-q", "--detach", str(self.tmp / "wt"))
        d = main / ".tempo" / "T-001"
        d.mkdir(parents=True)
        (d.parent / "config.yaml").write_text("version: 1\nworktree:\n  before_run: [touch ran]\n")
        run = CONFIG.parents[1] / "skills" / "orchestrator" / "scripts" / "tempo_run.py"
        for text, _ in self.BAD_FILES:
            self.nfile.write_text(text)
            (self.tmp / "wt" / "ran").unlink(missing_ok=True)
            r = subprocess.run([sys.executable, str(run), "--task", str(d), "--max", "0", "--", "test -e ran"],
                               cwd=self.tmp / "wt", capture_output=True, text=True, env={**self.env, "TEMPO_NOTIFY": "0"})
            self.assertEqual(r.returncode, 0, (text, r.stdout, r.stderr))
            self.assertNotIn("CONFIG: not resolved", r.stdout, text)

    def test_config_errors_never_quote_a_value(self):
        cases = (("slack: https://hooks.slack.com/services/T0/B0/SECRETXYZ\n", "slack"),
                 ("pushover: {app_token: 12345}\n", "pushover.app_token"),
                 ("pushover: {priority: 9}\n", "pushover.priority"),
                 ("quiet_hours: {start: SECRETXYZ, end: '07:00'}\n", "quiet_hours"),
                 ("slack: {channel: C0, mention: [SECRETXYZ]}\n", "slack.mention"),
                 ("slack:\n  channel: a\n bad: SECRETXYZ\n", "line"))
        banned = ("SECRETXYZ", "12345", "42SECRET", "B0/QA")
        for text, key in cases:
            self.nfile.write_text(text)
            for cmd in (("check",), ("notify-settings", "--reveal"), ("qa",), ("resolve",)):
                r = self.run_cfg(*cmd)
                out = r.stdout + r.stderr
                for b in banned:
                    self.assertNotIn(b, out, (text, cmd))
                self.assertIn(str(self.nfile), out, (text, cmd))
                self.assertIn(key, out, (text, cmd))
        self.nfile.unlink()
        self.write("notify:\n  slack: {webhook_url: [42SECRET]}\n", "config.local.yaml")
        for cmd in (("check",), ("notify-settings", "--reveal"), ("qa",)):
            r = self.run_cfg(*cmd)
            self.assertEqual(r.returncode, 1, (cmd, r.stdout))
            self.assertNotIn("42SECRET", r.stdout + r.stderr)
            self.assertIn("notify.slack.webhook_url", r.stdout + r.stderr)
        # the same in a committed file and in a workspace file
        self.write("version: 1\nnotify:\n  slack: {bot_token: [42SECRET]}\n")
        self.write("", "config.local.yaml")
        r = self.run_cfg("check")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("42SECRET", r.stdout + r.stderr)
        # a YAML error gives line and column, no snippet
        self.write("version: 1\n")
        self.nfile.write_text("slack:\n  channel: a\n bad: SECRETXYZ\n")
        r = self.run_cfg("check")
        self.assertRegex(r.stdout, r"not valid YAML at line \d+, column \d+")

    def test_no_criterion_tags_in_the_files_this_part_ships(self):
        import re
        tag = re.compile("A" + "C-[0-9]+")  # built in two parts so this line is no hit itself
        files = [CONFIG / "scripts" / "tempo_config.py", CONFIG / "defaults.yaml", CONFIG / "templates" / "config.yaml",
                 CONFIG / "schema" / "tempo-config.schema.json", CONFIG / "SKILL.md", Path(__file__)]
        for f in files:
            for n, line in enumerate(f.read_text().splitlines(), 1):
                self.assertIsNone(tag.search(line), f"{f.name}:{n}: {line.strip()}")

    def test_mention_is_described_as_a_member_id(self):
        for f in ("defaults.yaml", "schema/tempo-config.schema.json", "templates/config.yaml", "../../commands/init.md"):
            for line in (CONFIG / f).read_text().splitlines():
                if "mention" in line:
                    self.assertNotIn("<@", line, (f, line))
        text = (CONFIG / "defaults.yaml").read_text()
        self.assertIn("U123ABC", [l for l in text.splitlines() if "mention:" in l][0])

    def test_notify_settings_hides_secrets_unless_reveal(self):
        self.nfile.write_text("pushover:\n  user_key: uQA\n  app_token: aQA\nslack_destinations:\n  acme:\n    webhook_url: https://hooks.example/QA\n")
        self.nfile.chmod(0o600)
        self.write("version: 1\nnotify:\n  slack: {destination: acme}\n")
        out = self.ok("notify-settings")
        for secret in ("uQA", "aQA", "hooks.example"):
            self.assertNotIn(secret, out)
        n = json.loads(out)["notify"]
        self.assertEqual((n["pushover"]["user_key"], n["pushover"]["app_token"], n["slack"]["webhook_url"]), ("<set>",) * 3)
        self.assertIsNone(n["slack"]["bot_token"])
        n = json.loads(self.ok("notify-settings", "--reveal"))["notify"]
        self.assertEqual((n["pushover"]["user_key"], n["pushover"]["app_token"], n["slack"]["webhook_url"]),
                         ("uQA", "aQA", "https://hooks.example/QA"))

    def test_notify_settings_names_each_secret_source(self):
        self.nfile.write_text("pushover:\n  app_token: aQA\n")
        self.nfile.chmod(0o600)
        self.write("version: 1\nnotify:\n  slack: {bot_token: '${env:QA_BOT}'}\n")
        s = self.settings(env={"TEMPO_PUSHOVER_USER_KEY": "uQA", "QA_BOT": "bQA"})
        self.assertEqual(s["sources"], {"pushover.app_token": f"file:{self.nfile}",
                                        "pushover.user_key": "env:TEMPO_PUSHOVER_USER_KEY",
                                        "slack.bot_token": "envref:QA_BOT"})
        self.assertNotIn("bQA", json.dumps(s))
        # a later layer wins the source; a secret nobody sets has none
        self.write("notify:\n  pushover: {app_token: lQA}\n", "config.local.yaml")
        s = self.settings(env={"QA_BOT": "bQA"})
        self.assertEqual(s["sources"]["pushover.app_token"], f"file:{self.repo / '.tempo' / 'config.local.yaml'}")
        self.assertNotIn("pushover.user_key", s["sources"])
        self.assertEqual(set(s["sources"]) - set(SECRETS), set())

    def test_a_world_readable_user_file_warns(self):
        if os.name != "posix":
            self.skipTest("POSIX modes")
        self.nfile.write_text("pushover:\n  app_token: aQA\n")
        line = f"{self.nfile} holds secrets and is readable by others: chmod 600 {self.nfile}"
        for mode in (0o644, 0o640, 0o604):
            self.nfile.chmod(mode)
            self.assertIn("WARN: " + line, self.ok("check").splitlines(), oct(mode))
            self.assertIn("WARN: " + line, self.settings()["warnings"], oct(mode))
        self.nfile.chmod(0o600)
        self.assertNotIn("WARN: " + line, self.ok("check").splitlines())
        self.assertEqual(self.settings()["warnings"], [])
        self.nfile.unlink()  # no file, no warning
        self.assertEqual(self.settings()["warnings"], [])

    # ---- named Slack destinations ----

    def mkrepo(self, name, config=None, local=None, parent=None):
        d = (parent or self.tmp) / name
        (d / ".tempo").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        (d / ".tempo" / "config.yaml").write_text(config or "version: 1\n")
        if local:
            (d / ".tempo" / "config.local.yaml").write_text(local)
        return d

    def named(self, repo, *args, env=None):
        r = subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(repo), "notify-settings",
                            *map(str, args)], capture_output=True, text=True, env={**self.env, **(env or {})})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def user_file(self, text):
        self.nfile.write_text(text)
        self.nfile.chmod(0o600)

    DESTS = ("pushover: {user_key: uQA}\nquiet_hours: {start: '22:00', end: '07:00'}\nslack_destinations:\n"
             "  acme: {webhook_url: 'http://127.0.0.1:9/hooks/A'}\n  beta: {webhook_url: 'http://127.0.0.1:9/hooks/B'}\n"
             "  ws: {webhook_url: 'http://127.0.0.1:9/hooks/W'}\n")

    def workspace(self, defaults="", repos=("x", "y")):
        ws = self.tmp / "w"
        (ws / ".tempo").mkdir(parents=True)
        (ws / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\n" + defaults + "repos:\n" + "".join(f"  {r}: {{path: {r}}}\n" for r in repos))
        return ws

    def test_a_repo_names_a_user_level_slack_destination(self):
        self.user_file(self.DESTS)
        self.write("version: 1\nnotify:\n  slack: {destination: acme}\n")
        self.assertIn("PASS: ", self.ok("check"))  # a destination name is no secret
        s = self.settings()
        self.assertEqual(s["notify"]["slack"]["destination"], "acme")
        self.assertEqual(s["notify"]["slack"]["webhook_url"], "<set>")
        self.assertEqual(s["sources"]["slack.webhook_url"], f"file:{self.nfile}")
        self.assertEqual(s["project"], str(self.repo))
        self.assertNotIn("hooks/A", json.dumps(s))
        s = self.settings("--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/A"))
        # a destination's bot and mention replace the repo's own keys
        self.user_file("slack_destinations:\n  bot: {bot_token: xoxb-QA, channel: C0D, mention: U123ABC}\n")
        self.write("version: 1\nnotify:\n  slack: {destination: bot, channel: C0REPO, mention: U0REPO}\n")
        n = self.settings("--reveal")["notify"]["slack"]
        self.assertEqual((n["bot_token"], n["channel"], n["mention"], n["webhook_url"]), ("xoxb-QA", "C0D", "U123ABC", None))
        # the destination may keep its secret in an env var
        self.user_file("slack_destinations:\n  envd: {webhook_url: '${env:QA_HOOK}'}\n")
        self.write("version: 1\nnotify:\n  slack: {destination: envd}\n")
        s = self.settings(env={"QA_HOOK": "http://127.0.0.1:9/hooks/E"})
        self.assertEqual(s["sources"]["slack.webhook_url"], "envref:QA_HOOK")
        self.assertEqual(s["notify"]["slack"]["webhook_url"], "<set>")
        # a destination that is off keeps Slack off for the repo
        self.user_file("slack_destinations:\n  paused: {enabled: false, webhook_url: 'http://127.0.0.1:9/hooks/O'}\n")
        self.write("version: 1\nnotify:\n  slack: {destination: paused}\n")
        self.assertIs(self.settings()["notify"]["slack"]["enabled"], False)

    def test_a_repo_that_names_no_destination_gets_no_slack(self):
        self.user_file(self.DESTS + "slack: {webhook_url: 'http://127.0.0.1:9/hooks/L'}\n")
        s = self.settings("--reveal")
        n = s["notify"]
        self.assertEqual((n["slack"]["webhook_url"], n["slack"]["bot_token"], n["slack"]["destination"]), (None, None, None))
        self.assertEqual(n["pushover"]["user_key"], "uQA")
        self.assertEqual(n["quiet_hours"], {"start": "22:00", "end": "07:00"})
        self.assertEqual(s["warnings"], [])
        self.assertNotIn("slack.webhook_url", s["sources"])

    def test_an_unknown_destination_warns_and_sends_no_slack(self):
        self.write("version: 1\nnotify:\n  slack: {destination: nope}\n")
        self.user_file(self.DESTS)
        line = (f"WARN: notify.slack.destination: no Slack destination 'nope' in {self.nfile}: "
                f"nothing is sent to Slack for {self.repo}")
        s = self.settings("--reveal")
        self.assertIsNone(s["notify"]["slack"]["webhook_url"])
        self.assertIn(line, s["warnings"])
        self.assertEqual(s["notify"]["slack"]["destination"], "nope")
        self.assertIn(line, self.ok("check").splitlines())  # check warns, it does not fail
        self.nfile.unlink()  # a missing file is the same
        self.assertIn(line, self.settings()["warnings"])
        # a repo's own inline secret does not rescue an unknown name
        self.write("notify:\n  slack: {webhook_url: 'http://127.0.0.1:9/hooks/I'}\n", "config.local.yaml")
        self.assertIsNone(self.settings("--reveal")["notify"]["slack"]["destination"])

    def test_a_workspace_child_falls_back_to_the_workspace_destination(self):
        self.user_file(self.DESTS)
        ws = self.workspace("defaults:\n  notify:\n    slack: {destination: ws}\n")
        self.mkrepo("x", parent=ws)
        self.mkrepo("y", "version: 1\nnotify:\n  slack: {destination: beta}\n", parent=ws)
        got = [self.named(p)["notify"]["slack"]["destination"] for p in (ws, ws / "x", ws / "y")]
        self.assertEqual(got, ["ws", "ws", "beta"])
        s = self.named(ws, "--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/W"))
        self.assertEqual(s["project"], str(ws))
        self.assertEqual(self.named(ws / "y")["project"], str(ws / "y"))
        # a workspace entry's own notify counts as the repo's
        (ws / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\ndefaults:\n  notify:\n    slack: {destination: ws}\nrepos:\n"
            "  x: {path: x, notify: {slack: {destination: acme}}}\n  y: {path: y}\n")
        self.assertEqual(self.named(ws / "x")["notify"]["slack"]["destination"], "acme")

    def test_the_legacy_user_slack_block_is_the_default_destination(self):
        legacy = "slack: {webhook_url: 'http://127.0.0.1:9/hooks/L'}\n"
        self.user_file(self.DESTS + legacy)
        c = self.mkrepo("c")
        f = self.mkrepo("f", "version: 1\nnotify:\n  slack: {destination: default}\n")
        self.assertIsNone(self.named(c, "--reveal")["notify"]["slack"]["webhook_url"])
        s = self.named(f, "--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/L"))
        self.assertEqual(s["sources"]["slack.webhook_url"], f"file:{self.nfile}")
        self.assertEqual(s["warnings"], [])
        # the kill switch: enabled false in the legacy block turns every repo's Slack off, named or inline
        self.user_file(self.DESTS + "slack: {enabled: false, webhook_url: 'http://127.0.0.1:9/hooks/L'}\n")
        named = self.mkrepo("g", "version: 1\nnotify:\n  slack: {destination: acme}\n")
        inline = self.mkrepo("h", local="notify:\n  slack: {webhook_url: 'http://127.0.0.1:9/hooks/I'}\n")
        for r in (f, named, inline, c):
            self.assertIs(self.named(r)["notify"]["slack"]["enabled"], False, r)
        # slack_destinations.default wins over the legacy block, with a warning
        self.user_file(self.DESTS + "  default: {webhook_url: 'http://127.0.0.1:9/hooks/D'}\n" + legacy)
        s = self.named(f, "--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/D"))
        self.assertIn(f"WARN: {self.nfile}: slack: ignored, slack_destinations.default is set", s["warnings"])

    def test_slack_env_vars_are_not_read_and_warn(self):
        self.user_file(self.DESTS)
        self.write("version: 1\nnotify:\n  slack: {destination: acme}\n")
        env = {"TEMPO_SLACK_WEBHOOK_URL": "http://127.0.0.1:9/x", "TEMPO_SLACK_BOT_TOKEN": "xoxb-E",
               "TEMPO_SLACK_CHANNEL": "C0ENV", "TEMPO_PUSHOVER_USER_KEY": "uE", "TEMPO_PUSHOVER_APP_TOKEN": "aE"}
        r = self.run_cfg("notify-settings", "--reveal", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(r.stdout)
        n = s["notify"]
        self.assertTrue(n["slack"]["webhook_url"].endswith("/hooks/A"))  # as the files resolve it
        self.assertEqual((n["slack"]["bot_token"], n["slack"]["channel"]), (None, None))
        self.assertEqual((n["pushover"]["user_key"], n["pushover"]["app_token"]), ("uE", "aE"))
        for var in ("TEMPO_SLACK_WEBHOOK_URL", "TEMPO_SLACK_BOT_TOKEN", "TEMPO_SLACK_CHANNEL"):
            self.assertIn(f"WARN: {var} is not read: Slack is set per repo; name a destination of {self.nfile} in the repo "
                          f"and put ${{env:{var}}} in that destination", s["warnings"])
        self.assertEqual(len(s["warnings"]), 3)
        self.assertEqual(self.settings(env={"TEMPO_SLACK_CHANNEL": ""})["warnings"], [])  # empty: not set

    def test_slack_destinations_are_validated_without_values(self):
        self.user_file("slack_destinations:\n  'bad name': {webhook_url: 'http://127.0.0.1:9/hooks/SECRET'}\n"
                       "  acme: {webhook_url: 'http://127.0.0.1:9/hooks/SECRET', colour: red}\n")
        r = self.run_cfg("check", self.nfile)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("FAIL:", out)
        self.assertRegex(out, r"slack_destinations: .*bad name.*does not match")
        self.assertIn(f"{self.nfile}: slack_destinations.acme: unknown key(s): colour", out)
        for banned in ("SECRET", "hooks", "red"):
            self.assertNotIn(banned, out)
        for cmd in (("check",), ("notify-settings",)):  # the same through the layer
            r = self.run_cfg(*cmd)
            self.assertEqual(r.returncode, 1, cmd)
            self.assertNotIn("SECRET", r.stdout + r.stderr)
        # the repo file does not take the map
        bad = self.mkrepo("bad-repo", "version: 1\nnotify:\n  slack_destinations:\n    acme: {webhook_url: 'http://127.0.0.1:9/hooks/SECRET'}\n")
        r = self.run_cfg("check", bad / ".tempo" / "config.yaml")
        self.assertEqual(r.returncode, 1)
        self.assertIn("notify: unknown key(s): slack_destinations", r.stdout)
        self.assertNotIn("SECRET", r.stdout + r.stderr)
        # a value that is not a mapping, and a map that is none
        for text in ("slack_destinations: [a]\n", "slack_destinations:\n  acme: 'http://127.0.0.1:9/hooks/SECRET'\n"):
            self.user_file(text)
            r = self.run_cfg("check", self.nfile)
            self.assertEqual(r.returncode, 1, text)
            self.assertNotIn("SECRET", r.stdout)
        # a literal destination name passes the committed-secret check
        self.write("version: 1\nnotify:\n  slack: {destination: acme}\n")
        self.nfile.unlink()
        self.assertIn("PASS: ", self.ok("check", self.repo / ".tempo" / "config.yaml"))

    def test_the_last_layer_with_slack_decides_named_or_inline(self):
        self.user_file(self.DESTS)
        ws = self.workspace("defaults:\n  notify:\n    slack: {destination: ws}\n", repos=("x", "y", "z"))
        self.mkrepo("x", parent=ws)
        self.mkrepo("z", local="notify:\n  slack: {webhook_url: 'http://127.0.0.1:9/hooks/Z'}\n", parent=ws)
        s = self.named(ws / "z", "--reveal")
        self.assertIsNone(s["notify"]["slack"]["destination"])
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/Z"))
        self.assertEqual(s["sources"]["slack.webhook_url"], f"file:{ws / 'z' / '.tempo' / 'config.local.yaml'}")
        # a repo's name over an inline ${env:NAME} from the workspace defaults
        (ws / ".tempo" / "workspace.yaml").write_text(
            "version: 1\nworkspace: {name: w}\ndefaults:\n  notify:\n    slack: {webhook_url: '${env:QA_HOOK_W}'}\n"
            "repos: {x: {path: x}, z: {path: z}, y: {path: y}}\n")
        self.mkrepo("y", "version: 1\nnotify:\n  slack: {destination: beta}\n", parent=ws)
        env = {"QA_HOOK_W": "http://127.0.0.1:9/hooks/WI"}
        s = self.named(ws / "y", "--reveal", env=env)
        self.assertEqual(s["notify"]["slack"]["destination"], "beta")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/B"))
        self.assertEqual(s["sources"]["slack.webhook_url"], f"file:{self.nfile}")
        s = self.named(ws / "x", "--reveal", env=env)  # a child that names none inherits the inline one
        self.assertIsNone(s["notify"]["slack"]["destination"])
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/WI"))
        self.assertEqual(s["sources"]["slack.webhook_url"], "envref:QA_HOOK_W")
        # a repo with only an inline webhook in config.local.yaml still resolves it
        s = self.named(self.mkrepo("only", local="notify:\n  slack: {webhook_url: 'http://127.0.0.1:9/hooks/O'}\n"), "--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/O"))
        self.assertIsNone(s["notify"]["slack"]["destination"])

    def test_notify_destinations_lists_modes_and_sources_without_values(self):
        legacy = "slack: {bot_token: xoxb-SECRET, channel: C0L}\n"
        self.user_file(self.DESTS + "  envd: {webhook_url: '${env:QA_HOOK}'}\n  paused: {enabled: false}\n" + legacy)
        r = self.run_cfg("notify-destinations", repo=False, env={"QA_HOOK": "http://127.0.0.1:9/hooks/SECRET"})
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["file"], str(self.nfile))
        self.assertEqual(out["errors"], [])
        d = out["destinations"]
        self.assertEqual(sorted(d), ["acme", "beta", "default", "envd", "paused", "ws"])
        self.assertEqual(d["acme"], {"mode": "webhook", "job_mode": "webhook", "enabled": True, "sources": {"slack.webhook_url": f"file:{self.nfile}"}})
        self.assertEqual(d["envd"]["sources"], {"slack.webhook_url": "envref:QA_HOOK"})
        self.assertEqual((d["default"]["mode"], d["default"]["enabled"]), ("bot", True))
        self.assertEqual(d["default"]["sources"], {"slack.bot_token": f"file:{self.nfile}"})
        self.assertEqual((d["paused"]["mode"], d["paused"]["enabled"]), (None, False))
        self.assertNotIn("SECRET", r.stdout)
        # a map entry named default hides the legacy block
        self.user_file(self.DESTS + "  default: {webhook_url: 'http://127.0.0.1:9/hooks/D'}\n" + legacy)
        d = json.loads(self.run_cfg("notify-destinations", repo=False).stdout)["destinations"]
        self.assertEqual(d["default"]["mode"], "webhook")
        # a missing and a broken file: exit 0, the errors say why, no values
        self.nfile.unlink()
        r = self.run_cfg("notify-destinations", repo=False)
        out = json.loads(r.stdout)
        self.assertEqual((r.returncode, out["destinations"]), (0, {}))
        self.assertTrue(out["errors"] and str(self.nfile) in out["errors"][0], out)
        self.nfile.write_text("slack_destinations:\n  acme: {webhook_url: 'http://127.0.0.1:9/hooks/SECRET', colour: red}\n")
        r = self.run_cfg("notify-destinations", repo=False)
        out = json.loads(r.stdout)
        self.assertEqual((r.returncode, out["destinations"]), (0, {}))
        self.assertIn("colour", out["errors"][0])
        self.assertNotIn("SECRET", r.stdout)

    def test_a_destination_name_that_yaml_does_not_read_as_a_string_fails_check(self):
        for name in ("off", "on", "123"):
            self.user_file(f"slack_destinations:\n  {name}: {{webhook_url: 'http://127.0.0.1:9/hooks/SECRET'}}\n")
            r = self.run_cfg("check", self.nfile)
            self.assertEqual(r.returncode, 1, (name, r.stdout))
            self.assertRegex(r.stdout, r"slack_destinations: name '.*' does not match")
            self.assertNotIn("SECRET", r.stdout)
            self.assertEqual(self.run_cfg("notify-settings").returncode, 1, name)
            self.assertEqual(json.loads(self.run_cfg("notify-destinations", repo=False).stdout)["destinations"], {}, name)
        self.user_file("slack_destinations:\n  'off': {webhook_url: 'http://127.0.0.1:9/hooks/A'}\n")  # quoted: a string
        self.assertEqual(self.run_cfg("check", self.nfile).returncode, 0)

    def test_notify_destinations_keeps_the_destinations_that_resolved(self):
        self.user_file("slack_destinations:\n  a: {webhook_url: 'http://127.0.0.1:9/hooks/A'}\n"
                       "  b: {webhook_url: '${env:QA_NOPE_UNSET}'}\n")
        r = self.run_cfg("notify-destinations", repo=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["destinations"]["a"]["mode"], "webhook")
        self.assertEqual(out["destinations"]["b"]["mode"], None)
        self.assertEqual(out["destinations"]["b"]["sources"], {"slack.webhook_url": "envref:QA_NOPE_UNSET"})
        self.assertEqual(len(out["errors"]), 1)
        self.assertIn("QA_NOPE_UNSET", out["errors"][0])
        self.assertNotIn("SECRET", r.stdout)
        # with the variable set, both are fine and no error remains
        out = json.loads(self.run_cfg("notify-destinations", repo=False, env={"QA_NOPE_UNSET": "http://x"}).stdout)
        self.assertEqual((out["destinations"]["b"]["mode"], out["errors"]), ("webhook", []))

    def test_an_unset_env_in_one_destination_costs_only_that_destination(self):
        pre = "pushover: {user_key: uQA, app_token: aQA}\n"
        acme = "  acme: {webhook_url: 'http://127.0.0.1:9/hooks/A'}\n"
        for label, text in (("destination", pre + "slack_destinations:\n" + acme + "  beta: {webhook_url: '${env:QA_HOOK_B_UNSET}'}\n"),
                            ("legacy", pre + "slack_destinations:\n" + acme + "slack: {webhook_url: '${env:QA_HOOK_B_UNSET}'}\n")):
            self.user_file(text)
            name = "beta" if label == "destination" else "default"
            r = self.mkrepo("r" + label, "version: 1\nnotify:\n  slack: {destination: acme}\n")
            s = self.mkrepo("s" + label, f"version: 1\nnotify:\n  slack: {{destination: {name}}}\n")
            t = self.mkrepo("t" + label)
            got = self.named(r, "--reveal")
            self.assertEqual(got["notify"]["pushover"]["user_key"], "uQA", label)
            self.assertTrue(got["notify"]["slack"]["webhook_url"].endswith("/hooks/A"), label)
            self.assertFalse([w for w in got["warnings"] if "QA_HOOK_B_UNSET" in w], label)
            got = self.named(s, "--reveal")
            self.assertEqual(got["notify"]["pushover"]["user_key"], "uQA", label)
            self.assertEqual(got["notify"]["slack"]["destination"], name)
            self.assertIsNone(got["notify"]["slack"]["webhook_url"], label)
            self.assertEqual(got["warnings"], [f"WARN: Slack destination '{name}': webhook_url comes from "
                                               f"${{env:QA_HOOK_B_UNSET}}, which is not set: nothing is sent to Slack for {s}"], label)
            self.assertNotIn("${env:", json.dumps(got["notify"]), label)
            self.assertEqual(self.named(t, "--reveal")["notify"]["pushover"]["user_key"], "uQA", label)
            out = json.loads(self.run_cfg("notify-destinations", repo=False).stdout)
            self.assertIn("acme", out["destinations"])
            self.assertIn(name, out["destinations"])
            self.assertIn("QA_HOOK_B_UNSET", " ".join(out["errors"]), label)

    def test_a_slack_env_var_read_through_a_destination_gives_no_warning(self):
        self.user_file("slack_destinations:\n  acme: {webhook_url: '${env:TEMPO_SLACK_WEBHOOK_URL}'}\n")
        env = {"TEMPO_SLACK_WEBHOOK_URL": "http://127.0.0.1:9/hooks/V", "TEMPO_SLACK_CHANNEL": "C0ENV"}
        named = self.mkrepo("named", "version: 1\nnotify:\n  slack: {destination: acme}\n")
        inline = self.mkrepo("inline", local="notify:\n  slack: {webhook_url: '${env:TEMPO_SLACK_WEBHOOK_URL}'}\n")
        for repo in (named, inline):
            s = self.named(repo, "--reveal", env=env)
            self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/V"), repo)
            self.assertEqual(len(s["warnings"]), 1, s["warnings"])
            self.assertIn("TEMPO_SLACK_CHANNEL is not read", s["warnings"][0])
            self.assertFalse([w for w in s["warnings"] if "TEMPO_SLACK_WEBHOOK_URL is not read" in w])

    def test_a_channel_read_from_the_environment_is_read_and_listed(self):
        self.user_file("slack_destinations:\n  bot: {bot_token: '${env:TEMPO_SLACK_BOT_TOKEN}', channel: '${env:TEMPO_SLACK_CHANNEL}'}\n")
        env = {"TEMPO_SLACK_BOT_TOKEN": "xoxb-QA", "TEMPO_SLACK_CHANNEL": "C0QA"}
        named = self.mkrepo("named", "version: 1\nnotify:\n  slack: {destination: bot}\n")
        inline = self.mkrepo("inline", local="notify:\n  slack: {bot_token: xoxb-L, channel: '${env:TEMPO_SLACK_CHANNEL}'}\n")
        for repo in (named, inline):
            s = self.named(repo, "--reveal", env=env)
            self.assertEqual(s["notify"]["slack"]["channel"], "C0QA", repo)
            self.assertEqual(s["warnings"], [], repo)
            self.assertNotIn("slack.channel", s["sources"])  # sources name secrets only
        out = json.loads(self.run_cfg("notify-destinations", repo=False, env=env).stdout)
        self.assertEqual(out["destinations"]["bot"]["sources"], {"slack.bot_token": "envref:TEMPO_SLACK_BOT_TOKEN",
                                                                  "slack.channel": "envref:TEMPO_SLACK_CHANNEL"})
        self.assertNotIn("C0QA", json.dumps(out))

    def test_an_unset_mention_does_not_say_slack_is_off(self):
        self.user_file("slack_destinations:\n  beta: {webhook_url: 'http://127.0.0.1:9/hooks/B', mention: '${env:QA_MENTION_UNSET}'}\n"
                       "  bot: {bot_token: xoxb-QA, channel: '${env:QA_CHANNEL_UNSET}'}\n")
        r = self.mkrepo("r", "version: 1\nnotify:\n  slack: {destination: beta}\n")
        s = self.named(r, "--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/B"))
        self.assertIsNone(s["notify"]["slack"]["mention"])
        self.assertEqual(s["warnings"], [f"WARN: Slack destination 'beta': mention comes from ${{env:QA_MENTION_UNSET}}, "
                                         f"which is not set: Slack is sent for {r} without it"])
        b = self.mkrepo("b", "version: 1\nnotify:\n  slack: {destination: bot}\n")  # no mode left: nothing is sent
        self.assertEqual(self.named(b)["warnings"], [f"WARN: Slack destination 'bot': channel comes from ${{env:QA_CHANNEL_UNSET}}, "
                                                     f"which is not set: nothing is sent to Slack for {b}"])

    def test_an_unset_key_of_a_disabled_destination_says_nothing_is_sent(self):
        self.user_file("slack_destinations:\n  beta: {enabled: false, webhook_url: 'http://127.0.0.1:9/hooks/B', mention: '${env:QA_MENTION_UNSET}'}\n"
                       "  acme: {webhook_url: 'http://127.0.0.1:9/hooks/A', mention: '${env:QA_MENTION_UNSET}'}\n")
        line = "WARN: Slack destination '{}': mention comes from ${{env:QA_MENTION_UNSET}}, which is not set: {} {}"
        for name, cfg, dest in (("q", "slack: {destination: beta}", "beta"),
                                ("r", "slack: {destination: acme, enabled: false}", "acme"),
                                ("s", "enabled: false\n  slack: {destination: acme}", "acme")):
            repo = self.mkrepo(name, f"version: 1\nnotify:\n  {cfg}\n")
            self.assertEqual(self.named(repo)["warnings"], [line.format(dest, "nothing is sent to Slack for", repo)], name)
        t = self.mkrepo("t", "version: 1\nnotify:\n  slack: {destination: acme}\n")
        self.assertEqual(self.named(t)["warnings"], [f"WARN: Slack destination 'acme': mention comes from ${{env:QA_MENTION_UNSET}}, "
                                                     f"which is not set: Slack is sent for {t} without it"])

    def cfg_run(self, repo, *args, env=None):
        return subprocess.run([*RUN, str(CONFIG / "scripts" / "tempo_config.py"), "--repo", str(repo), *map(str, args)],
                              capture_output=True, text=True, env={**self.env, **(env or {})})

    def test_an_unset_env_in_the_repos_own_slack_costs_only_that_key(self):
        self.user_file("pushover: {user_key: uQA, app_token: aQA}\nslack_destinations:\n  acme: {webhook_url: 'http://127.0.0.1:9/hooks/A'}\n")
        def warn(key, var, tail, project):
            return f"WARN: notify.slack.{key} comes from ${{env:{var}}}, which is not set: {tail} {project}"
        r = self.mkrepo("r", local="notify:\n  slack: {bot_token: xoxb-L, channel: '${env:TEMPO_SLACK_CHANNEL}'}\n")
        s = self.named(r, "--reveal")
        self.assertEqual((s["notify"]["slack"]["channel"], s["notify"]["slack"]["bot_token"], s["notify"]["pushover"]["user_key"]),
                         (None, "xoxb-L", "uQA"))
        self.assertEqual(s["warnings"], [warn("channel", "TEMPO_SLACK_CHANNEL", "nothing is sent to Slack for", r)])
        self.assertEqual(self.cfg_run(r, "resolve", "--format", "json").returncode, 0)
        c = self.cfg_run(r, "check")
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)
        self.assertIn(warn("channel", "TEMPO_SLACK_CHANNEL", "nothing is sent to Slack for", r), c.stdout)
        s = self.named(r, "--reveal", env={"TEMPO_SLACK_CHANNEL": "C0QA"})
        self.assertEqual((s["notify"]["slack"]["channel"], s["warnings"]), ("C0QA", []))
        m = self.mkrepo("m", local="notify:\n  slack: {webhook_url: 'http://127.0.0.1:9/hooks/M', mention: '${env:QA_MENTION_UNSET}'}\n")
        self.assertEqual(self.named(m)["warnings"], [warn("mention", "QA_MENTION_UNSET", "Slack is sent for", f"{m} without it")])
        o = self.mkrepo("o", local="notify:\n  slack: {enabled: false, bot_token: xoxb-L, channel: '${env:QA_C_UNSET}'}\n")
        self.assertEqual(self.named(o)["warnings"], [warn("channel", "QA_C_UNSET", "nothing is sent to Slack for", o)])
        committed = "version: 1\nnotify:\n  slack: {webhook_url: '${env:QA_HOOK_UNSET}'}\n"
        c = self.mkrepo("c", committed, "notify:\n  slack: {webhook_url: 'http://127.0.0.1:9/hooks/C'}\n")
        s = self.named(c, "--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/C"))
        self.assertNotIn("QA_HOOK_UNSET", json.dumps(s["warnings"]))
        n = self.mkrepo("n", committed, "notify:\n  slack: {destination: acme}\n")
        s = self.named(n, "--reveal")
        self.assertTrue(s["notify"]["slack"]["webhook_url"].endswith("/hooks/A"))
        self.assertNotIn("QA_HOOK_UNSET", json.dumps(s["warnings"]))
        u = self.mkrepo("u", committed)
        self.assertEqual(self.cfg_run(u, "resolve", "--format", "json").returncode, 0)
        self.assertEqual(self.named(u)["warnings"], [warn("webhook_url", "QA_HOOK_UNSET", "nothing is sent to Slack for", u)])

    def test_notify_settings_names_each_env_referenced_slack_key(self):
        self.user_file("slack_destinations:\n  bot: {bot_token: '${env:TEMPO_SLACK_BOT_TOKEN}', channel: '${env:TEMPO_SLACK_CHANNEL}'}\n"
                       "  lit: {webhook_url: 'http://127.0.0.1:9/hooks/A'}\n")
        both = {"bot_token": "TEMPO_SLACK_BOT_TOKEN", "channel": "TEMPO_SLACK_CHANNEL"}
        setenv = {"TEMPO_SLACK_BOT_TOKEN": "xoxb-V", "TEMPO_SLACK_CHANNEL": "C0V"}
        bot = self.mkrepo("bot", "version: 1\nnotify:\n  slack: {destination: bot}\n")
        inline = self.mkrepo("inline", local="notify:\n  slack: {bot_token: xoxb-L, channel: '${env:TEMPO_SLACK_CHANNEL}'}\n")
        for env in ({}, setenv):
            self.assertEqual(self.named(bot, env=env)["slack_env"], both)
            self.assertEqual(self.named(inline, env=env)["slack_env"], {"channel": "TEMPO_SLACK_CHANNEL"})
        lit = self.mkrepo("lit", "version: 1\nnotify:\n  slack: {destination: lit}\n")
        none = self.mkrepo("none")
        self.assertEqual((self.named(lit)["slack_env"], self.named(none)["slack_env"]), ({}, {}))
        mix = self.mkrepo("mix", "version: 1\nnotify:\n  slack: {destination: bot}\n", "notify:\n  slack: {mention: '${env:QA_M}'}\n")
        self.assertEqual(self.named(mix)["slack_env"], both)
        for repo in (bot, inline):
            got = self.named(repo, env=setenv)  # redacted: a variable's value is nowhere in it
            self.assertNotIn("xoxb-V", json.dumps(got))
            self.assertNotIn("C0V", json.dumps(got["slack_env"]) + json.dumps(got["sources"]))
            self.assertFalse({"slack.channel", "slack.mention"} & set(got["sources"]))

    def test_notify_destinations_gives_the_mode_left_without_env_values(self):
        self.user_file("slack_destinations:\n  w1: {webhook_url: 'http://127.0.0.1:9/hooks/1', mention: '${env:QA_M}'}\n"
                       "  w2: {webhook_url: 'http://127.0.0.1:9/hooks/2', bot_token: '${env:QA_T}', channel: C1}\n"
                       "  n1: {bot_token: xoxb-QA, channel: '${env:QA_C}'}\n  n2: {webhook_url: '${env:QA_H}'}\n"
                       "  b1: {bot_token: xoxb-QA, channel: C1}\n")
        want = {"w1": "webhook", "w2": "webhook", "n1": None, "n2": None, "b1": "bot"}
        for env in ({}, {"QA_M": "m", "QA_T": "xoxb-T", "QA_C": "C2", "QA_H": "http://127.0.0.1:9/hooks/H"}):
            out = json.loads(self.run_cfg("notify-destinations", repo=False, env=env).stdout)
            self.assertEqual({k: v["job_mode"] for k, v in out["destinations"].items()}, want)
            self.assertNotIn("xoxb-T", json.dumps(out))
        out = json.loads(self.run_cfg("notify-destinations", repo=False, env={"QA_C": "C2"}).stdout)
        self.assertEqual((out["destinations"]["n1"]["mode"], out["destinations"]["n1"]["job_mode"]), ("bot", None))

    def test_a_legacy_block_without_a_secret_is_no_destination(self):
        acme = "slack_destinations:\n  acme: {webhook_url: 'http://127.0.0.1:9/hooks/A'}\n"
        self.user_file("slack: {enabled: false}\n" + acme)
        out = json.loads(self.run_cfg("notify-destinations", repo=False).stdout)
        self.assertEqual(list(out["destinations"]), ["acme"])
        r = self.mkrepo("r", "version: 1\nnotify:\n  slack: {destination: acme}\n")
        s = self.named(r)
        self.assertIs(s["notify"]["slack"]["enabled"], False)  # the kill switch still works
        self.assertFalse([w for w in s["warnings"] if "slack: ignored" in w])
        self.user_file("slack: {enabled: false}\n" + acme + "  default: {webhook_url: 'http://127.0.0.1:9/hooks/D'}\n")
        self.assertFalse([w for w in self.named(r)["warnings"] if "slack: ignored" in w])
        self.user_file("slack: {mention: U123ABC}\n" + acme)
        out = json.loads(self.run_cfg("notify-destinations", repo=False).stdout)
        self.assertEqual(list(out["destinations"]), ["acme"])
        self.user_file("slack: {webhook_url: 'http://127.0.0.1:9/hooks/L'}\n" + acme)
        out = json.loads(self.run_cfg("notify-destinations", repo=False).stdout)
        self.assertEqual(sorted(out["destinations"]), ["acme", "default"])


QA = """\
qa:
  surfaces:
    - {name: stack, kind: service, start: docker compose up, stop: docker compose down}
    - {name: api, kind: api, needs: [stack], start: cd server && pnpm start:dev, url: http://localhost:3000, paths: [server/**]}
    - {name: coach-web, kind: web, needs: [api], start: cd apps/coach && flutter run -d web-server, paths: [apps/coach/**]}
    - {name: coach-android, kind: android, needs: [api], start: flutter run, screenshot: "adb exec-out screencap -p > {out}", paths: [apps/coach/android/**]}
  accounts:
    - {role: coach, user: c@x.io}
  seed: pnpm seed
"""

FIELDS = "summary,status,issuetype,parent,subtasks,issuelinks,description,labels,priority"
BLOCKS = {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"}
JIRA_ISSUES = [
    {"key": "AV-101", "self": "https://acme.atlassian.net/rest/api/2/issue/1", "fields": {
        "summary": "Export  CSV", "status": {"name": "To Do", "statusCategory": {"key": "new"}},
        "issuetype": {"name": "Story"}, "parent": {"key": "AV-100"}, "subtasks": [{"key": "AV-102"}],
        "issuelinks": [{"type": BLOCKS, "inwardIssue": {"key": "AV-99"}}, {"type": BLOCKS, "outwardIssue": {"key": "AV-103"}},
                       {"type": {"name": "Relates", "inward": "relates to", "outward": "relates to"}, "outwardIssue": {"key": "AV-5"}}],
        "description": "Add a CSV download.", "labels": ["reports"], "priority": {"name": "High"}}},
    {"key": "AV-102", "self": "https://acme.atlassian.net/rest/api/2/issue/2", "fields": {
        "summary": "CSV button", "status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
        "issuetype": {"name": "Sub-task"}, "parent": {"key": "AV-101"}, "subtasks": [], "issuelinks": [],
        "description": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Put it top right."}]}]},
        "labels": [], "priority": None}},
    {"key": "AV-104", "self": "https://acme.atlassian.net/rest/api/2/issue/4", "fields": {
        "summary": "Old one", "status": {"name": "Done", "statusCategory": {"key": "done"}},
        "issuetype": {"name": "Task"}, "parent": None, "subtasks": [], "issuelinks": [], "description": None,
        "labels": [], "priority": {"name": "Low"}}},
]
# A stand-in for atlassian-multi's atl.py: logs its argv, answers search with FAKE_ATL_ISSUES (cut to -n) and the
# agile board API with pages of 2, honouring startAt and dropping done issues when a jql param is given.
FAKE_ATL = r"""
import json, os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(["atl"] + a) + "\n")
if os.environ.get("FAKE_ATL_FAIL"):
    sys.exit("atl: " + os.environ["FAKE_ATL_FAIL"])
issues = json.load(open(os.environ["FAKE_ATL_ISSUES"]))
if a[:2] == ["jira", "search"]:
    print(json.dumps(issues[:int(a[a.index("-n") + 1])]))
elif a[0] == "api":
    params = dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x == "--param")
    if "jql" in params:
        issues = [i for i in issues if i["fields"]["status"]["statusCategory"]["key"] != "done"]
    start = int(params["startAt"])
    print(json.dumps({"startAt": start, "maxResults": 2, "total": len(issues), "issues": issues[start:start + 2]}))
"""
# A stand-in for gh: logs its argv and answers from FAKE_GH (a JSON map of the argv joined by spaces to
# [exit code, stdout]); an argv it does not know exits 1 with a 404, as an old GHES does for sub-issues.
FAKE_GH = r"""
import json, os, sys
a = " ".join(sys.argv[1:])
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(["gh"] + sys.argv[1:]) + "\n")
code, out = json.load(open(os.environ["FAKE_GH"])).get(a, [1, None])
if code:
    sys.exit("HTTP 404: Not Found (" + a + ")")
print(out if isinstance(out, str) else json.dumps(out))
"""


def gh_issue(repo, n, title, state="OPEN", body=""):
    return {"number": n, "title": title, "body": body, "labels": [{"name": "bug"}] if n == 1 else [],
            "state": state, "url": f"https://github.com/{repo}/issues/{n}"}


FAKE_STATE_GH = """import json, os, sys
if os.environ.get("GH_STUB_FAIL"):
    print("gh: no network", file=sys.stderr); sys.exit(1)
print(json.dumps({"state": os.environ.get("GH_STUB_STATE", "CLOSED")}))
"""
FAKE_STATE_ATL = """import os, sys
print("# " + sys.argv[-1] + ": a title")
print("https://x/browse/" + sys.argv[-1] + "  [work]")
print("type: Story | status: " + os.environ["FAKE_STATUS"] + " | priority: High")
"""


@unittest.skipIf(SKIP, SKIP)
class TicketStateTest(unittest.TestCase):
    """ticket-state: whether a task's ticket is closed, read through gh and atl."""
    setUp, write, cfg = Config.setUp, Config.write, Config.cfg

    def stubs(self):
        bin_ = self.tmp / "bin"
        bin_.mkdir(exist_ok=True)
        (self.tmp / "gh.py").write_text(FAKE_STATE_GH)
        (bin_ / "gh").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.tmp / "gh.py"}" "$@"\n')
        (bin_ / "gh").chmod(0o755)
        self.env["PATH"] = f"{bin_}{os.pathsep}{self.env['PATH']}"

    def atl(self, status):
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.3.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True, exist_ok=True)
        (d / "atl.py").write_text(FAKE_STATE_ATL)
        self.env["FAKE_STATUS"] = status

    def test_github_and_none_and_unknown(self):
        self.stubs()
        self.assertEqual(self.cfg("ticket-state", "7"), "TICKET-STATE: 7 CLOSED CLOSED\n")
        self.assertEqual(self.cfg("ticket-state", "7-2"), "TICKET-STATE: 7 CLOSED CLOSED\n")  # the suffix claim --more adds
        self.assertEqual(self.cfg("ticket-state", "#7"), "TICKET-STATE: 7 CLOSED CLOSED\n")
        self.env["GH_STUB_STATE"] = "OPEN"
        self.assertEqual(self.cfg("ticket-state", "7-2"), "TICKET-STATE: 7 OPEN OPEN\n")
        self.assertEqual(self.cfg("ticket-state", "T-005"), "TICKET-STATE: NONE T-005\n")
        self.assertEqual(self.cfg("ticket-state", "slug-name"), "TICKET-STATE: NONE slug-name\n")
        self.env["GH_STUB_FAIL"] = "1"
        out = self.cfg("ticket-state", "7-2")
        self.assertRegex(out, r"^TICKET-STATE: UNKNOWN 7 .*no network.*\n$")
        self.assertEqual(len(out.splitlines()), 1)

    def test_jira_status_line(self):
        self.write('version: 1\ntask:\n  trackers:\n    - type: jira\n      ticket_pattern: "\\\\b(AV-\\\\d+)\\\\b"\n')
        for status, state in (("Done", "CLOSED"), ("closed", "CLOSED"), ("RESOLVED", "CLOSED"), ("Cancelled", "CLOSED"),
                              ("Won't Do", "CLOSED"), ("In Progress", "OPEN"), ("To Do", "OPEN")):
            self.atl(status)
            self.assertEqual(self.cfg("ticket-state", "AV-12-2"), f"TICKET-STATE: AV-12 {state} {status}\n")
        shutil.rmtree(self.tmp / "claude")
        self.assertRegex(self.cfg("ticket-state", "AV-12"), r"^TICKET-STATE: UNKNOWN AV-12 .*atlassian-multi is not installed")


@unittest.skipIf(SKIP, SKIP)
class Tickets(unittest.TestCase):
    """tickets: a source's tickets for /tempo:campaign, through atl.py from the plugin cache and gh."""
    setUp, write, cfg = Config.setUp, Config.write, Config.cfg

    def fakes(self, issues=JIRA_ISSUES, gh=None):
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.3.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True, exist_ok=True)
        (d / "atl.py").write_text(FAKE_ATL)
        (self.tmp / "issues.json").write_text(json.dumps(issues))
        (self.tmp / "gh.json").write_text(json.dumps(gh or {}))
        (self.tmp / "fake_gh.py").write_text(FAKE_GH)
        bin_ = self.tmp / "bin"
        bin_.mkdir(exist_ok=True)
        (bin_ / "gh").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.tmp / "fake_gh.py"}" "$@"\n')
        (bin_ / "gh").chmod(0o755)
        self.log = self.tmp / "calls.log"
        self.env.update(FAKE_LOG=str(self.log), FAKE_ATL_ISSUES=str(self.tmp / "issues.json"), FAKE_GH=str(self.tmp / "gh.json"),
                        PATH=f"{bin_}{os.pathsep}{self.env['PATH']}")

    def calls(self, tool):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        self.log.write_text("")
        return [c[1:] for c in map(json.loads, lines) if c[0] == tool]

    def test_jql_lists_through_atl_with_the_done_filter_before_order_by(self):
        self.fakes(JIRA_ISSUES[:2])
        out = self.cfg("tickets", "--jql", "project = AV OR labels = x ORDER BY created", "--project", "AV")
        self.assertEqual(self.calls("atl"), [["jira", "search", "(project = AV OR labels = x) AND statusCategory != Done ORDER BY created",
                                              "-p", "AV", "-n", "101", "--fields", FIELDS, "--json"]])
        self.assertEqual(out, "TICKET: AV-101\tStory\tTo Do\tExport CSV\tparent=AV-100\tsubtasks=AV-102\tblocks=AV-103\tblocked_by=AV-99\n"
                              "TICKET: AV-102\tSub-task\tIn Progress\tCSV button\tparent=AV-101\tsubtasks=-\tblocks=-\tblocked_by=-\n"
                              "TICKETS: 2 from jira jql project = AV OR labels = x ORDER BY created\n")
        self.cfg("tickets", "--jql", "assignee = currentUser()", "--all", "--account", "work")
        self.assertEqual(self.calls("atl"), [["jira", "search", "assignee = currentUser()", "-n", "101", "--fields", FIELDS,
                                              "--json", "-a", "work"]])  # no -p: atl uses its project file

    def test_jql_json_normalises_links_subtasks_and_bodies(self):
        self.fakes()
        t = json.loads(self.cfg("tickets", "--jql", "project = AV", "--all", "--json"))
        self.assertEqual([x["key"] for x in t], ["AV-101", "AV-102", "AV-104"])
        self.assertEqual(t[0], {"key": "AV-101", "tracker": "jira", "title": "Export  CSV", "type": "Story", "status": "To Do",
                                "status_category": "todo", "url": "https://acme.atlassian.net/browse/AV-101",
                                "parent": "AV-100", "subtasks": ["AV-102"],
                                "links": [{"kind": "blocked_by", "rel": "is blocked by", "key": "AV-99"},
                                          {"kind": "blocks", "rel": "blocks", "key": "AV-103"},
                                          {"kind": "other", "rel": "relates to", "key": "AV-5"}],
                                "labels": ["reports"], "priority": "High", "description": "Add a CSV download."})
        self.assertEqual((t[1]["status_category"], t[1]["description"], t[1]["priority"]), ("in-progress", "Put it top right.", None))
        self.assertEqual((t[2]["status_category"], t[2]["description"], t[2]["parent"]), ("done", "", None))

    def test_limit_warns_when_more_are_available(self):
        self.fakes()
        out = self.cfg("tickets", "--jql", "project = AV", "--all", "--limit", "2")
        self.assertIn("-n", self.calls("atl")[0])
        self.assertEqual(out.splitlines()[-2:], ["TICKETS: 2 from jira jql project = AV", "WARN: more than 2 tickets; raise --limit"])
        self.assertEqual(len(json.loads(self.cfg("tickets", "--jql", "project = AV", "--all", "--limit", "2", "--json"))), 2)

    def test_epic_and_sprint_build_their_jql(self):
        self.fakes(JIRA_ISSUES[:1])
        self.assertIn("TICKETS: 1 from jira epic AV-100\n", self.cfg("tickets", "--epic", "AV-100"))
        self.assertEqual(self.calls("atl")[0][:5], ["jira", "search", "(parent = AV-100) AND statusCategory != Done ORDER BY rank", "-p", "AV"])
        self.cfg("tickets", "--sprint", "42", "--project", "AV", "--all")
        self.assertEqual(self.calls("atl")[0][:5], ["jira", "search", "sprint = 42 ORDER BY rank", "-p", "AV"])

    def test_board_pages_the_agile_api_and_leaves_done_out(self):
        self.fakes()
        out = self.cfg("tickets", "--board", "7", "--account", "work")
        calls = self.calls("atl")
        self.assertEqual(calls[0], ["api", "GET", "/rest/agile/1.0/board/7/issue", "--param", f"fields={FIELDS}", "--param",
                                    "maxResults=50", "--param", "startAt=0", "--param", "jql=statusCategory != Done", "-a", "work", "--json"])
        self.assertEqual(len(calls), 1)  # the fake's total, 2, is reached on the first page
        self.assertEqual(out.splitlines()[-1], "TICKETS: 2 from jira board 7")
        out = self.cfg("tickets", "--board", "7", "--all")
        self.assertEqual([c[8] for c in self.calls("atl")], ["startAt=0", "startAt=2"])
        self.assertEqual(out.splitlines()[-2:], ["TICKET: AV-104\tTask\tDone\tOld one\tparent=-\tsubtasks=-\tblocks=-\tblocked_by=-",
                                                 "TICKETS: 3 from jira board 7"])
        self.assertIn("WARN: more than 2 tickets", self.cfg("tickets", "--board", "7", "--all", "--limit", "2"))

    def test_zero_tickets_is_not_an_error(self):
        self.fakes([])
        self.assertEqual(self.cfg("tickets", "--jql", "project = AV"), "TICKETS: 0 from jira jql project = AV\n")
        self.assertEqual(self.cfg("tickets", "--jql", "project = AV", "--json"), "[]\n")

    def test_missing_atl_bad_flags_and_atl_errors_fail_loudly(self):
        out = self.cfg("tickets", "--epic", "AV-100", code=2)  # CLAUDE_CONFIG_DIR has no plugin
        self.assertEqual(out, "TICKETS: FAILED atlassian-multi is not installed. Fix: claude plugin install "
                              "atlassian-multi@jorgelrj-skills, then atl init\n")
        self.fakes()
        self.env["FAKE_ATL_FAIL"] = "no account for project AV"
        self.assertEqual(self.cfg("tickets", "--jql", "x", code=2), "TICKETS: FAILED atl: no account for project AV. Fix: atl doctor\n")
        for flags, why in ((("--all",), "give exactly one source"), (("--epic", "AV-1", "--board", "3"), "(got --epic, --board)"),
                           (("--epic", "av"), "--epic takes a Jira key"), (("--board", "x"), "--board takes a number"),
                           (("--epic", "AV-1", "--project", "AV"), "--project goes with --jql or --sprint"),
                           (("--gh-project", "acme"), "--gh-project takes OWNER/NUMBER"), (("--jql", "x", "--limit", "0"), "--limit")):
            self.assertIn(why, self.cfg("tickets", *flags, code=1))
        self.assertEqual(self.calls("atl"), [["jira", "search", "(x) AND statusCategory != Done", "-n", "101", "--fields", FIELDS, "--json"]])

    @unittest.skipIf(os.name == "nt", "the gh stub is a shell script")
    def test_gh_issues_read_sub_issues_and_blocked_by_and_survive_a_missing_endpoint(self):
        fields = "number,title,body,labels,state,url"
        api = "api repos/o/r/issues/"
        self.fakes(gh={
            "repo view --json nameWithOwner -q .nameWithOwner": [0, "o/r"],
            f"issue list --state open --limit 101 --json {fields} --search label:sprint":
                [0, [gh_issue("o/r", 1, "Epic-ish", body="Do it all"), gh_issue("o/r", 2, "Part"), gh_issue("o/r", 3, "Later")]],
            f"issue list --state all --limit 3 --json {fields}": [0, [gh_issue("o/r", 1, "A"), gh_issue("o/r", 2, "B", "CLOSED"),
                                                                      gh_issue("o/r", 3, "C")]],
            api + "1/sub_issues": [0, [{"number": 2, "html_url": "https://github.com/o/r/issues/2"}]],
            api + "1/dependencies/blocked_by": [0, []],
            api + "3/sub_issues": [0, []],
            api + "3/dependencies/blocked_by": [0, [{"number": 1, "html_url": "https://github.com/o/r/issues/1"},
                                                    {"number": 9, "html_url": "https://github.com/x/y/issues/9"}]],
        })  # issue 2's endpoints 404, as on an old GHES
        t = json.loads(self.cfg("tickets", "--gh-issues", "label:sprint", "--repo", self.repo, "--json"))
        self.assertEqual([x["key"] for x in t], ["#1", "#2", "#3"])
        self.assertEqual(t[0], {"key": "#1", "tracker": "github", "title": "Epic-ish", "type": "issue", "status": "OPEN",
                                "status_category": "todo", "url": "https://github.com/o/r/issues/1", "parent": None,
                                "subtasks": ["#2"], "links": [{"kind": "blocks", "rel": "blocks", "key": "#3"}],
                                "labels": ["bug"], "priority": None, "description": "Do it all"})
        self.assertEqual((t[1]["parent"], t[1]["subtasks"], t[1]["links"]), ("#1", [], []))
        self.assertEqual(t[2]["links"], [{"kind": "blocked_by", "rel": "is blocked by", "key": "#1"},
                                         {"kind": "blocked_by", "rel": "is blocked by", "key": "x/y#9"}])
        out = self.cfg("tickets", "--gh-issues", "--all", "--limit", "2")
        self.assertEqual(out.splitlines(), ["TICKET: #1\tissue\tOPEN\tA\tparent=-\tsubtasks=#2\tblocks=-\tblocked_by=-",  # #3 was cut
                                            "TICKET: #2\tissue\tCLOSED\tB\tparent=#1\tsubtasks=-\tblocks=-\tblocked_by=-",
                                            "TICKETS: 2 from github issues", "WARN: more than 2 tickets; raise --limit"])

    @unittest.skipIf(os.name == "nt", "the gh stub is a shell script")
    def test_gh_project_keeps_issues_and_keys_other_repos_with_their_name(self):
        fields = "number,title,body,labels,state,url"
        items = [{"content": {"type": "Issue", "number": 1, "repository": "o/r", "url": "https://github.com/o/r/issues/1"}},
                 {"content": {"type": "DraftIssue", "title": "an idea"}},
                 {"content": {"type": "PullRequest", "number": 5, "url": "https://github.com/o/r/pull/5"}},
                 {"content": {"type": "Issue", "number": 7, "repository": "x/y", "url": "https://github.com/x/y/issues/7"}},
                 {"content": {"type": "Issue", "number": 8, "repository": "x/y", "url": "https://github.com/x/y/issues/8"}}]
        self.fakes(gh={
            "repo view --json nameWithOwner -q .nameWithOwner": [0, "o/r"],
            "project item-list 4 --owner acme --format json --limit 101": [0, {"items": items, "totalCount": 5}],
            f"issue view 1 --repo o/r --json {fields}": [0, gh_issue("o/r", 1, "Here")],
            f"issue view 7 --repo x/y --json {fields}": [0, gh_issue("x/y", 7, "There")],
            f"issue view 8 --repo x/y --json {fields}": [0, gh_issue("x/y", 8, "Shut", "CLOSED")],
            "api repos/x/y/issues/7/dependencies/blocked_by": [0, [{"number": 1, "html_url": "https://github.com/o/r/issues/1"}]],
        })
        t = json.loads(self.cfg("tickets", "--gh-project", "acme/4", "--json"))
        self.assertEqual([x["key"] for x in t], ["#1", "x/y#7"])
        self.assertEqual(t[0]["links"], [{"kind": "blocks", "rel": "blocks", "key": "x/y#7"}])
        self.assertEqual(t[1]["links"], [{"kind": "blocked_by", "rel": "is blocked by", "key": "#1"}])
        self.assertIn(["api", "repos/x/y/issues/7/sub_issues"], self.calls("gh"))
        self.assertEqual(self.cfg("tickets", "--gh-project", "acme/4", "--all").splitlines()[-1], "TICKETS: 3 from github project acme/4")
        self.env["FAKE_GH"] = str(self.tmp / "none.json")
        (self.tmp / "none.json").write_text("{}")
        out = self.cfg("tickets", "--gh-project", "acme/4", code=2)
        self.assertTrue(out.startswith("TICKETS: FAILED HTTP 404"), out)
        self.assertIn("Fix: gh auth status", out)


TRACKERS = """\
task:
  trackers:
    - type: jira
      ticket_pattern: "\\\\b(POD-\\\\d+)\\\\b"
      sync: {assign: true, start: In Progress}
    - type: github
      ticket_pattern: "(?:#|/issues/)(\\\\d+)"
      sync: {pr: In review}
"""


if __name__ == "__main__":
    unittest.main()
