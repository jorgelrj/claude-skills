"""Tests for tempo_affected.py: which tests a change affects, and which commands are a whole folder or suite."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_affected as ta  # noqa: E402

FILES = {
    "py/pyproject.toml": "", "py/src/shop/__init__.py": "", "py/src/shop/cart.py": "x = 1", "py/src/shop/tax.py": "y = 1",
    "py/tests/test_cart.py": "def test_a(): pass", "py/tests/test_total.py": "from shop.cart import (\n    x,\n)\n",
    "py/tests/test_flow.py": "from shop import tax\n", "py/tests/test_other.py": "import json\n",
    "web/package.json": '{"name": "@org/web"}', "web/src/api/client.ts": "", "web/src/api/index.ts": "", "web/src/menu.vue": "",
    "web/test/client.spec.ts": "import { a } from '../src/api/client.js'", "web/test/barrel.test.ts": "import a from '@/api'",
    "web/test/menu_open.test.ts": "import M from '../src/menu.vue'", "web/test/far.test.ts": "import { q } from 'other/client'",
    "app/pubspec.yaml": "name: coach\n", "app/lib/a/plan.dart": "", "app/test/plan_test.dart": "",
    "app/test/screens_test.dart": "import 'package:coach/a/plan.dart';", "app/test/unrelated_test.dart": "import 'package:other/a/plan.dart';",
    "api/pom.xml": "", "api/src/main/java/com/x/Tax.java": "", "api/src/test/java/com/x/FlowTest.java": "import com.x.Tax;\n",
    "svc/go.mod": "module example.test/svc\n", "svc/pkg/tax/tax.go": "", "svc/pkg/tax/rate_test.go": "package tax",
    "svc/cmd/run_test.go": 'package cmd\nimport (\n\t"example.test/svc/pkg/tax"\n)\n', "contracts/a.json": "{}",
}


class Affected(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="tempo-affected-")
        cls.addClassCleanup(tmp.cleanup)
        cls.repo = Path(tmp.name)
        cls.git("init", "-q", "-b", "main")
        cls.base = cls.commit(FILES)

    @classmethod
    def git(cls, *args):
        return subprocess.run(["git", "-C", str(cls.repo), "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    @classmethod
    def commit(cls, files):
        for name, text in files.items():
            p = cls.repo / name
            if text is None:
                p.unlink()
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        cls.git("add", "-A")
        cls.git("commit", "-q", "-m", "x")
        return cls.git("rev-parse", "HEAD")

    def look(self, *paths, **kw):
        found = ta.affected(self.repo, self.base, self.base, paths=paths, **kw)
        return {t["test"]: t["groups"] for t in found["tests"]}, found

    def test_name_and_import_find_the_tests_in_each_language(self):
        for path, want in {
            "py/src/shop/cart.py": {"py/tests/test_cart.py": ["name"], "py/tests/test_total.py": ["import"]},
            "py/src/shop/tax.py": {"py/tests/test_flow.py": ["import"]},
            "web/src/api/client.ts": {"web/test/client.spec.ts": ["name", "import"]},
            "web/src/api/index.ts": {"web/test/barrel.test.ts": ["import"]},
            "web/src/menu.vue": {"web/test/menu_open.test.ts": ["import"]},
            "app/lib/a/plan.dart": {"app/test/plan_test.dart": ["name"], "app/test/screens_test.dart": ["import"]},
            "api/src/main/java/com/x/Tax.java": {"api/src/test/java/com/x/FlowTest.java": ["import"]},
            "svc/pkg/tax/tax.go": {"svc/pkg/tax/rate_test.go": ["import"], "svc/cmd/run_test.go": ["import"]},
        }.items():
            self.assertEqual(self.look(path)[0], want, path)

    def test_the_diff_between_two_commits_with_every_group(self):
        head = self.commit({"py/tests/test_new.py": "def test_n(): pass", "contracts/a.json": "{1}", "py/src/shop/tax.py": None, "docs.md": "x"})
        self.addCleanup(self.git, "reset", "-q", "--hard", self.base)
        config = {"tests": {"always": ["py/tests/test_other.py", "py/tests"], "when": [
            {"paths": ["contracts/**"], "run": "web/test/far.test.ts"}, {"paths": ["nothing/**"], "run": ["py/tests/test_cart.py"]}]}}
        found = ta.affected(self.repo, self.base, head, config=config, orders=["py/tests/test_total.py", "py/tests/test_gone.py"], repro="py/tests/test_new.py")
        self.assertEqual({t["test"]: (t["groups"], t["because"]) for t in found["tests"]}, {
            "py/tests/test_total.py": (["order"], []), "py/tests/test_new.py": (["repro", "changed"], ["py/tests/test_new.py"]),
            "py/tests/test_flow.py": (["import"], ["py/src/shop/tax.py"]),  # it still imports the deleted file
            "py/tests/test_other.py": (["always"], []), "web/test/far.test.ts": (["when"], ["contracts/a.json"])})
        self.assertEqual(ta.notes(found), ["MISSING: py/tests/test_gone.py (order)", "REFUSED: py/tests (tests.always): a whole folder"])

    def test_more_than_20_importing_tests_are_skipped_and_counted_the_other_groups_stay(self):
        many = {f"py/tests/test_m{i}.py": "import shop.cart\n" for i in range(20)}  # with test_total.py: 21
        head = self.commit(many)
        self.addCleanup(self.git, "reset", "-q", "--hard", self.base)
        found = ta.affected(self.repo, self.base, head, paths=["py/src/shop/cart.py"])
        self.assertEqual([t["test"] for t in found["tests"]], ["py/tests/test_cart.py"])
        self.assertEqual(ta.notes(found), ["SKIPPED: 21 test files import py/src/shop/cart.py"])

    def test_generated_files_and_snapshots_are_no_tests(self):
        for path, want in {"test/a_test.dart": True, "a.e2e.spec.tsx": True, "test_a.py": True, "ATest.java": True, "test/a_test.mocks.dart": False,
                           "__snapshots__/b.test.tsx.snap": False, "__snapshots__/b.test.js": False, "a_test.json": False}.items():
            self.assertEqual(ta.is_test(path), want, path)

    def test_a_code_file_without_a_known_test_is_named(self):
        found = self.look("contracts/a.json", "docs/readme.md", "web/package.json")[1]
        self.assertEqual(found["untested"], ["contracts/a.json"])


class Commands(unittest.TestCase):
    CONFIG = {"commands": {"test": "npm test", "test_one": "sh run.sh {pattern}"},
              "targets": [{"name": "web", "command": "cd app && flutter test --platform chrome"}]}

    def test_whole_folders_and_suites_are_told_from_scoped_runs(self):
        whole = ["npm test", 'export A="1"; npm test', "cd app && flutter test", "cd app && flutter test --platform chrome", "flutter test test/",
                 "flutter test test/widgets -j 2", "pytest", "pytest -q tests/unit", "pytest -n 4", "python3 -m unittest discover -s tests",
                 "go test ./...", "go test ./pkg/tax", "mvn -q test", "./gradlew :app:test", "make test", "uv run --quiet pytest", "npx jest --ci",
                 "pnpm --filter api test", "melos run test", "sh run.sh tests/", "tsc && npx vitest run", "cargo test -p core"]
        scoped = ["npm test -- src/a.test.ts", "flutter test test/a_test.dart --plain-name 'a b'", "pytest tests/test_a.py::test_b", "pytest -k cart tests",
                  "python3 -m unittest tests.test_a", "python3 -m unittest discover -s tests -p test_a.py", "go test ./pkg/tax -run '^TestTax$'",
                  "mvn -q test -Dtest=FlowTest", "./gradlew :app:test --tests com.x.FlowTest", "npx vitest run src/a.test.ts", "npm run typecheck",
                  "npm run lint", "./gradlew spotlessCheck", "make latest", "flutter analyze lib", "go vet ./...", "sh run.sh tests/a.txt", "cargo test tax"]
        for cmd in whole:
            self.assertTrue(ta.whole_run(cmd, self.CONFIG), cmd)
        for cmd in scoped:
            self.assertIsNone(ta.whole_run(cmd, self.CONFIG), cmd)

    def test_a_command_names_its_tests_from_any_folder(self):
        files = {"app/test/a_test.dart", "tests/test_a.py", "tests/unit/test_b.py"}
        for cmd, want in (("cd app && flutter test test/a_test.dart", ["app/test/a_test.dart"]), ("pnpm -C app run t test/a_test.dart", ["app/test/a_test.dart"]),
                          ("pytest tests/test_a.py::T::x tests/unit/test_b.py", ["tests/test_a.py", "tests/unit/test_b.py"]),
                          ("python -m unittest tests.test_a.T.x", ["tests/test_a.py"]), ("pytest other/test_a.py", [])):
            self.assertEqual(ta.tests_in(cmd, files), want, cmd)

    def test_order_lines(self):
        got = ta.order_lines("## 5 Verification\n- `a b` passes.\n- SLOW `c` passes.\n- CI: x_test (y)\n- LIVE AC-1: z\n  more `x`\n- run it\n1. `a`\n"
                             "- `a` and `b` pass.\n## 6 S\n- `no`\n")
        self.assertEqual([(k, t) for _, k, t in got], [("RUN", "a b"), ("SLOW", "c"), ("CI", "x_test (y)"), ("LIVE", "AC-1: z"), ("BAD", "- run it"),
                                                       ("BAD", "1. `a`"), ("BAD", "- `a` and `b` pass.")])


if __name__ == "__main__":
    unittest.main()
