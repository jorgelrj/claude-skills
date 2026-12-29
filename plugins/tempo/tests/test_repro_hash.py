"""tempo_repro.py: the repro guard's test source hash (issue #227), on a git fixture of the #216 case."""
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPT = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_repro.py"

REPRO_FILE = '''import unittest


def run_js(page, script):
    return page.evaluate(script)


class PageWithAStubEngine(unittest.TestCase):
    def test_reorient_keeps_the_panel(self):
        self.assertEqual(run_js(None, "panel()"), "kept")
'''
FIXED_FILE = REPRO_FILE.replace("    return page.evaluate(script)\n",
                                "    return page.evaluate(script) if page else \"kept\"\n")
LOOSENED = FIXED_FILE.replace('self.assertEqual(run_js(None, "panel()"), "kept")',
                              'self.assertTrue(run_js(None, "panel()"))')
JS_REPRO = "test('keeps the panel', () => { expect(run()).toBe('kept'); });\nfunction helper() { return 1; }\n"
JS_FIXED = JS_REPRO.replace("return 1;", "return 2;")
NAME = "PageWithAStubEngine"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def tool(*args):
    p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)
    return p.returncode, p.stdout.strip()


class Fixture(unittest.TestCase):
    rel = "tests/test_dash.py"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / self.rel).parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, text, rel=None):
        rel = rel or self.rel
        (self.repo / rel).write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c")
        return git(self.repo, "rev-parse", "HEAD")

    def blob(self, ref, rel=None):
        return git(self.repo, "rev-parse", f"{ref}:{rel or self.rel}")

    def hash_at(self, ref, name=NAME, rel=None):
        code, out = tool("hash", "--repo", str(self.repo), "--ref", ref, "--file", rel or self.rel,
                         "--name", name)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("SOURCE: "), out)
        return out[len("SOURCE: "):]

    def check(self, ref, *extra, rel=None):
        return tool("check", "--repo", str(self.repo), "--ref", ref, "--file", rel or self.rel, *extra)


class SourceHashTest(Fixture):
    def test_hash_is_sha256_of_the_class_segment(self):
        c = self.commit(REPRO_FILE)
        seg = REPRO_FILE[REPRO_FILE.index("class PageWithAStubEngine"):].rstrip("\n")
        self.assertEqual(self.hash_at(c), hashlib.sha256(seg.encode()).hexdigest())

    def test_ac1_a_fix_outside_the_test_keeps_the_hash_and_passes(self):
        repro = self.commit(REPRO_FILE)
        fix = self.commit(FIXED_FILE)
        self.assertNotEqual(self.blob(repro), self.blob(fix))
        h = self.hash_at(repro)
        self.assertEqual(h, self.hash_at(fix))
        code, out = self.check(fix, "--name", NAME, "--source-hash", h, "--blob", self.blob(repro))
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: compared test source"), out)

    def test_ac3_a_loosened_assertion_changes_the_hash_and_fails(self):
        repro = self.commit(REPRO_FILE)
        self.commit(FIXED_FILE)
        bad = self.commit(LOOSENED)
        h = self.hash_at(repro)
        self.assertNotEqual(h, self.hash_at(bad))
        code, out = self.check(bad, "--name", NAME, "--source-hash", h, "--blob", self.blob(repro))
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("FAIL: test source"), out)
        self.assertIn(NAME, out)

    def test_new_tests_in_the_class_pass_and_anything_that_can_weaken_it_fails(self):
        self.commit(REPRO_FILE)
        end = REPRO_FILE.rstrip("\n") + "\n\n    "
        good = "def helper_of_mine(self):\n        return 1\n\n    def test_more(self):\n        self.assertEqual(self.helper_of_mine(), 1)\n"
        cases = {"new test and helper": (end + good, 0),
                 "setup": (end + "def setUp(self):\n        pass\n", 1),
                 "overrides an assertion": (end + "def assertEqual(self, a, b):\n        pass\n", 1),
                 "same test again": (end + "def test_reorient_keeps_the_panel(self):\n        pass\n", 1),
                 "class attribute": (end + "run = None\n", 1),
                 "fixture": (end + "@pytest.fixture(autouse=True)\n    def other(self):\n        pass\n", 1),
                 "another base": (REPRO_FILE.replace("(unittest.TestCase)", "(Quiet, unittest.TestCase)"), 1),
                 "edited test and new test": (LOOSENED.rstrip("\n") + "\n\n    " + good, 1)}
        source = tool("hash", "--repo", str(self.repo), "--ref", "HEAD", "--file", self.rel, "--name", NAME)[1].split()[1]
        blob = git(self.repo, "rev-parse", f"HEAD:{self.rel}")
        for name, (text, want) in cases.items():
            with self.subTest(name):
                self.commit(text)
                code, out = tool("check", "--repo", str(self.repo), "--ref", "HEAD", "--file", self.rel, "--name", NAME, "--source-hash", source, "--blob", blob)
                self.assertEqual(code, want, out)

    def test_a_helper_that_may_override_one_of_a_base_fails(self):
        for base, code in (("Base", 1), ("TestCase", 0), ("django.test.TestCase", 1)):
            text = REPRO_FILE.replace("(unittest.TestCase)", f"({base})").replace("import unittest\n", "import unittest\nfrom unittest import TestCase\n", 1)
            old = self.commit(text)
            source = self.hash_at(old)
            for added, want in (("def make_app(self):\n        return 1\n", code), ("def test_more(self):\n        pass\n", 0)):
                self.commit(text.rstrip("\n") + "\n\n    " + added)
                with self.subTest(base=base, added=added):
                    self.assertEqual(self.check("HEAD", "--name", NAME, "--source-hash", source, "--blob", self.blob(old))[0], want)

    def test_a_decorator_added_to_the_test_changes_the_hash_and_fails(self):
        repro = self.commit(REPRO_FILE)
        skipped = self.commit(REPRO_FILE.replace("class PageWithAStubEngine",
                                                 '@unittest.skip("x")\nclass PageWithAStubEngine'))
        h = self.hash_at(repro)
        self.assertNotEqual(h, self.hash_at(skipped))
        code, out = self.check(skipped, "--name", NAME, "--source-hash", h, "--blob", self.blob(repro))
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("FAIL: test source"), out)

    def test_a_decorated_test_hash_covers_its_decorators(self):
        a = self.commit(REPRO_FILE.replace("class PageWithAStubEngine", "@unittest.skip(\"a\")\nclass PageWithAStubEngine"))
        b = self.commit(REPRO_FILE.replace("class PageWithAStubEngine", "@unittest.skip(\"b\")\nclass PageWithAStubEngine"))
        self.assertNotEqual(self.hash_at(a), self.hash_at(b))

    def test_class_method_name_resolves_to_the_class(self):
        c = self.commit(REPRO_FILE)
        self.assertEqual(self.hash_at(c, name=NAME + ".test_reorient_keeps_the_panel"), self.hash_at(c))

    def test_bare_def_resolves_to_the_module_level_def(self):
        repro = self.commit(REPRO_FILE)
        fix = self.commit(FIXED_FILE)
        self.assertNotEqual(self.hash_at(repro, name="run_js"), self.hash_at(fix, name="run_js"))

    def test_a_bare_name_does_not_resolve_to_a_method(self):
        c = self.commit(REPRO_FILE)
        code, out = tool("hash", "--repo", str(self.repo), "--ref", c, "--file", self.rel,
                         "--name", "test_reorient_keeps_the_panel")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("SOURCE: NIL ("), out)

    def test_unicode_source_hashes(self):
        c = self.commit(REPRO_FILE.replace('"kept"', '"gehalten \u00fc"'))
        self.assertEqual(len(self.hash_at(c)), 64)


class FallbackTest(Fixture):
    def nil(self, ref, name, rel=None):
        args = ["hash", "--repo", str(self.repo), "--ref", ref, "--file", rel or self.rel]
        if name:
            args += ["--name", name]
        code, out = tool(*args)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("SOURCE: NIL ("), out)
        return out

    def test_ac4_missing_name_falls_back_to_the_blob(self):
        repro = self.commit(REPRO_FILE)
        fix = self.commit(FIXED_FILE)
        self.nil(repro, "NoSuchTest")
        code, out = self.check(fix, "--name", "NoSuchTest", "--source-hash", "abc", "--blob", self.blob(repro))
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("FAIL: file blob compared (fallback:"), out)
        self.assertIn("NoSuchTest", out)
        code, out = self.check(repro, "--name", "NoSuchTest", "--blob", self.blob(repro))
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: compared file blob ("), out)

    def test_ac4_no_name_given_falls_back_to_the_blob(self):
        repro = self.commit(REPRO_FILE)
        fix = self.commit(FIXED_FILE)
        self.nil(repro, None)
        code, out = self.check(fix, "--blob", self.blob(repro))
        self.assertEqual(code, 1, out)
        self.assertIn("fallback", out)

    def test_ac4_syntax_error_falls_back_to_the_blob(self):
        repro = self.commit(REPRO_FILE)
        broken = self.commit(REPRO_FILE + "def (:\n")
        out = self.nil(broken, NAME)
        self.assertIn("parse", out)
        code, out = self.check(broken, "--name", NAME, "--source-hash", self.hash_at(repro),
                               "--blob", self.blob(repro))
        self.assertEqual(code, 1, out)
        self.assertIn("fallback", out)
        self.assertIn("parse", out)

    def test_ac4_a_js_file_falls_back_to_the_blob(self):
        rel = "tests/foo.test.js"
        repro = self.commit(JS_REPRO, rel)
        fix = self.commit(JS_FIXED, rel)
        out = self.nil(repro, "keeps the panel", rel)
        self.assertIn("not a Python file", out)
        code, out = self.check(fix, "--name", "keeps the panel", "--source-hash", "abc", "--blob",
                               self.blob(repro, rel), rel=rel)
        self.assertEqual(code, 1, out)
        self.assertIn("file blob compared (fallback: not a Python file)", out)
        code, out = self.check(repro, "--name", "keeps the panel", "--blob", self.blob(repro, rel), rel=rel)
        self.assertEqual(code, 0, out)

    def test_a_missing_file_at_the_ref_fails_without_raising(self):
        repro = self.commit(REPRO_FILE)
        code, out = self.check(repro, "--name", NAME, "--blob", "0" * 40, rel="tests/gone.py")
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("FAIL:"), out)

    def test_nil_source_hash_value_compares_the_blob(self):
        repro = self.commit(REPRO_FILE)
        code, out = self.check(repro, "--name", NAME, "--source-hash", "NIL (a script)",
                               "--blob", self.blob(repro))
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: compared file blob ("), out)


class BlobOnlyTest(Fixture):
    def test_ac5_only_a_blob_passes_at_the_repro_commit_and_fails_at_the_fix(self):
        repro = self.commit(REPRO_FILE)
        fix = self.commit(FIXED_FILE)
        blob = self.blob(repro)
        code, out = self.check(repro, "--name", NAME, "--blob", blob)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: compared file blob ("), out)
        code, out = self.check(fix, "--name", NAME, "--blob", blob)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("FAIL: file blob compared (fallback: no test source hash"), out)


class NameFormsTest(Fixture):
    METHOD = "test_reorient_keeps_the_panel"

    def test_f1_each_name_form_resolves_to_the_class(self):
        c = self.commit(REPRO_FILE)
        want = self.hash_at(c)
        forms = [
            f"test_dash.{NAME}.{self.METHOD}",
            f"`test_dash.{NAME}.{self.METHOD}` (test_dash.py:20)",
            f"tests/test_dash.py::{NAME}::{self.METHOD}",
            f"tests.test_dash.{NAME}",
        ]
        for f in forms:
            self.assertEqual(self.hash_at(c, name=f), want, f)

    def test_f1_a_module_qualified_backticked_name_passes_at_the_fix_commit(self):
        repro = self.commit(REPRO_FILE)
        fix = self.commit(FIXED_FILE)
        name = f"`test_dash.{NAME}.{self.METHOD}` (test_dash.py:9)"
        h = self.hash_at(repro, name=name)
        self.assertEqual(len(h), 64)
        code, out = self.check(fix, "--name", name, "--source-hash", h, "--blob", self.blob(repro))
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: compared test source"), out)

    def test_r2_a_later_duplicate_def_is_the_one_hashed(self):
        repro = self.commit(REPRO_FILE)
        cls = REPRO_FILE[REPRO_FILE.index("class PageWithAStubEngine"):]
        twice = self.commit(REPRO_FILE + "\n\n" + cls.replace(
            "assertEqual(run_js(None, \"panel()\"), \"kept\")", "assertTrue(1)"))
        h = self.hash_at(twice)
        self.assertEqual(len(h), 64)
        self.assertNotEqual(h, self.hash_at(repro))
        code, out = self.check(twice, "--name", NAME, "--source-hash", self.hash_at(repro),
                               "--blob", self.blob(repro))
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith(f"FAIL: test source {NAME} changed"), out)

    def test_r2_an_earlier_duplicate_above_the_unchanged_class_keeps_the_hash(self):
        repro = self.commit(REPRO_FILE)
        cls = REPRO_FILE[REPRO_FILE.index("class PageWithAStubEngine"):]
        early = self.commit(REPRO_FILE.replace(cls, "class PageWithAStubEngine:\n    pass\n\n\n" + cls))
        self.assertEqual(self.hash_at(early), self.hash_at(repro))


class StemNamedTest(Fixture):
    rel = "tests/test_login.py"
    SRC = ("import unittest\n\n\ndef helper():\n    return 1\n\n\ndef test_login():\n    assert helper() == 1\n\n\n"
           "class LoginTest(unittest.TestCase):\n    def test_login(self):\n        self.assertEqual(helper(), 1)\n")

    def seg(self, start):
        i = self.SRC.index(start)
        end = self.SRC.find("\n\n\n", i)
        return self.SRC[i:end if end > 0 else len(self.SRC)].rstrip("\n")

    def test_a_test_named_like_its_file_resolves_in_each_form(self):
        c = self.commit(self.SRC)
        want = hashlib.sha256(self.seg("def test_login").encode()).hexdigest()
        for f in ["test_login", "tests/test_login.py::test_login", "test_login.test_login",
                  "tests.test_login.test_login"]:
            self.assertEqual(self.hash_at(c, name=f), want, f)

    def test_a_class_in_a_stem_named_file_resolves_to_the_class(self):
        c = self.commit(self.SRC)
        want = hashlib.sha256(self.seg("class LoginTest").encode()).hexdigest()
        for f in ["LoginTest.test_login", "test_login.LoginTest.test_login"]:
            self.assertEqual(self.hash_at(c, name=f), want, f)

    def test_a_fix_in_helper_passes_for_a_stem_named_test(self):
        repro = self.commit(self.SRC)
        fix = self.commit(self.SRC.replace("return 1", "return 1  # fixed", 1))
        h = self.hash_at(repro, name="test_login")
        code, out = self.check(fix, "--name", "test_login", "--source-hash", h, "--blob", self.blob(repro))
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: compared test source"), out)


class ParametrizeIdTest(Fixture):
    def test_a_parametrize_id_is_dropped(self):
        c = self.commit(REPRO_FILE + "\n\ndef test_foo():\n    pass\n")
        want = self.hash_at(c)
        for f in [f"tests/test_dash.py::{NAME}::test_reorient_keeps_the_panel[1.5]",
                  f"tests/test_dash.py::{NAME}::test_reorient_keeps_the_panel[x-y]"]:
            self.assertEqual(self.hash_at(c, name=f), want, f)
        foo = self.hash_at(c, name="test_foo")
        for f in ["tests/test_dash.py::test_foo[a.b]", "test_foo[1.5]"]:
            self.assertEqual(self.hash_at(c, name=f), foo, f)


class RebindTest(Fixture):
    def nil_at(self, ref, name=NAME):
        code, out = tool("hash", "--repo", str(self.repo), "--ref", ref, "--file", self.rel, "--name", name)
        self.assertEqual(code, 0)
        return out

    def test_a_later_rebinding_gives_nil_and_the_blob_fails(self):
        repro = self.commit(REPRO_FILE)
        h = self.hash_at(repro)
        cases = [
            f'\n{NAME} = unittest.skip("x")({NAME})\n',
            f"\ndel {NAME}\n",
            f"\nfrom os import path as {NAME}\n",
            "\nfrom os import *\n",
            f"\nif True:\n    class {NAME}:\n        pass\n",
        ]
        for add in cases:
            ref = self.commit(REPRO_FILE + add)
            out = self.nil_at(ref)
            self.assertTrue(out.startswith(f"SOURCE: NIL ({NAME} is rebound at {self.rel}:"), (add, out))
            code, out = self.check(ref, "--name", NAME, "--source-hash", h, "--blob", self.blob(repro))
            self.assertEqual(code, 1, (add, out))
            self.assertTrue(out.startswith("FAIL: file blob compared (fallback: "), (add, out))

    def test_a_binding_before_the_class_leaves_the_hash(self):
        repro = self.commit(REPRO_FILE)
        before = self.commit(REPRO_FILE.replace("class PageWithAStubEngine", f"{NAME} = None\n\n\nclass PageWithAStubEngine"))
        self.assertEqual(self.hash_at(before), self.hash_at(repro))

    def test_a_binding_inside_a_def_is_not_module_scope(self):
        repro = self.commit(REPRO_FILE)
        inner = self.commit(REPRO_FILE + f"\n\ndef other():\n    {NAME} = 1\n    return {NAME}\n")
        self.assertEqual(self.hash_at(inner), self.hash_at(repro))


class ReasonTest(Fixture):
    def reason(self, ref, name):
        code, out = tool("hash", "--repo", str(self.repo), "--ref", ref, "--file", self.rel, "--name", name)
        self.assertEqual(code, 0)
        return out

    def test_the_nil_reasons(self):
        c = self.commit(REPRO_FILE)
        self.assertIn("tests/test_dash.py names a file, not a test", self.reason(c, "tests/test_dash.py"))
        self.assertIn("1abc is not a Python test name", self.reason(c, "1abc"))
        self.assertIn("no test name given", self.reason(c, "  "))
        self.assertIn("NoSuch not found in tests/test_dash.py", self.reason(c, "NoSuch"))


class MarkAndNoGuardTest(Fixture):
    def test_f2_a_blob_with_the_from_commit_mark_compares_the_hash_alone(self):
        repro = self.commit(REPRO_FILE)
        fix = self.commit(FIXED_FILE)
        marked = self.blob(repro) + " (from Commit)"
        code, out = self.check(repro, "--name", NAME, "--blob", marked)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: compared file blob ("), out)
        code, out = self.check(fix, "--name", NAME, "--blob", marked)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("FAIL: file blob compared (fallback: no test source hash"), out)

    def test_f3_a_script_repro_with_nil_hashes_has_no_guard(self):
        self.commit(REPRO_FILE)
        code, out = self.check("HEAD", "--blob", "NIL", rel=".tempo/T-9/repro/x.sh")
        self.assertEqual(code, 0, out)
        self.assertEqual(out, "PASS: no guard (no Test source or Test blob recorded)")
        code, out = self.check("HEAD", "--source-hash", "NIL (a script)", "--blob", "NIL (a script)",
                               rel=".tempo/T-9/repro/x.sh")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("PASS: no guard"), out)


if __name__ == "__main__":
    unittest.main()
