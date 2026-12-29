"""Tests for tempo_sensitive.py: which changed lines make a change need a security review."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts" / "tempo_sensitive.py"
sys.path.insert(0, str(SCRIPT.parent))
import tempo_sensitive as ts  # noqa: E402

HARM = {
    "DELETE": [("a.py", "    os.replace(tmp, target)"), ("a.py", 'run(["git", "-C", repo, "reset", "--hard", ref])'), ("a.ts", "await fs.promises.rm(dir, { recursive: true })"),
               ("a.dart", "await File(path).delete();"), ("A.java", "Files.deleteIfExists(target);"), ("a.kt", "dir.deleteRecursively()"), ("a.go", "if err := os.RemoveAll(dir); err != nil {"),
               ("a.rb", "User.where(old: true).destroy_all"), ("a.php", "unlink($file);"), ("a.sh", 'rm -rf "$dir"'), ("a.sh", "git branch -D old"), ("a.sql", "DELETE FROM users WHERE id = 1;"),
               ("a.ts", "await prisma.order.deleteMany({ where })"), ("a.sql", "update orders set state = 'x';"),
               ("a.js", "fs.writeFileSync(target, data)"), ("a.py", "p.write_text(data)"), ("a.py", "open(name(p), 'w').write(x)"), ("a.py", "with p.open('wb') as f:"),
               ("a.dart", "await file.writeAsString(text);"), ("a.py", "shutil.copyfile(a, b)"), ("a.swift", "try FileManager.default.removeItem(at: url)"),
               ("a.js", "await db.collection('u').doc(id).remove()")],
    "ACCESS": [("a.py", "os.chmod(path, 0o644)"), ("a.py", "fd = os.open(path, flags, 0o666)"), ("a.ts", "if (user.isAdmin) return next()"), ("a.dart", "await authService.signIn(email);"),
               ("A.java", '@PreAuthorize("hasRole(\'ADMIN\')")'), ("a.go", "role := claims.Role"), ("a.rb", "before_action :authenticate_user!"), ("ci.yml", "permissions:"),
               ("firestore.rules", "allow read, write: if true;"), ("a.sql", "create policy p on orders using (true);"), ("a.py", "requests.get(u, verify=False)")],
    "SECRETS": [("a.py", 'print(f"sent with {api_key}")'), ("a.ts", "const accessToken = res.token"), ("a.go", "Password string"), ("a.sh", "curl -H \"Authorization: Bearer $T\" $URL")],
    "MONEY": [("a.ts", "const total = unitPrice * qty"), ("a.py", "def refund(order):"), ("A.kt", "val currencyCode = locale.currency")],
    "MIGRATION": [("a.sql", "ALTER TABLE users ADD COLUMN age int;"), ("db/migrate/2026_add_x.rb", "x = 1"), ("a.dart", "onUpgrade: (db, from, to) async {"), ("a.py", "SCHEMA = 4")],
    "COMMAND": [("a.py", "exe = shutil.which('tool')"), ("a.py", "subprocess.run(cmd, shell=True)"), ("a.js", "exec(`ls ${dir}`)"), ("a.dart", "await Process.run('sh', ['-c', cmd]);"),
                ("A.java", "new ProcessBuilder(cmd).start();"), ("a.go", 'exec.Command("sh", arg)'), ("a.rb", "system(cmd)"), ("a.php", "shell_exec($cmd);"),
                ("a.py", 'db.execute(f"SELECT * FROM t WHERE id = {i}")'), ("a.ts", "res.sendFile(path.join(root, req.params.name))"), ("a.sh", 'eval "$line"'),
                ("a.py", "cur.execute(sql % name)"), ("a.py", "cur.execute(sql + name)"), ("a.py", "cur.execute(sql.format(name))"), ("a.rb", """User.where("name = '#{x}'")"""),
                ("a.py", "tar.extractall(dest)")],
    "KILL": [("a.py", "os.killpg(pid, 9)"), ("a.js", "process.kill(pid)"), ("a.go", "syscall.Kill(pid, 9)"), ("a.sh", 'pkill -f server'), ("a.sh", 'kill "$pid"'), ("a.py", '["taskkill", "/F"]')],
}
PLAIN = [("a.tsx", '<Button role="button" onClick={onOpen}>Open the list</Button>'), ("a.tsx", "      Enter your password to see the total price"), ("a.dart", "title: const Text('Please delete the old items'),"),
         ("a.ts", "const author = book.author ?? 'unknown';"), ("a.py", "# os.remove(path) would lose the file"), ("a.ts", "const m = /a+/.exec(name)"), ("a.kt", "val label = \"Your order is on its way\""),
         ("a.py", "syntax = parse(text)"), ("a.css", "color: red;"), ("a.py", "with open(p, 'r') as f:"), ("a.py", "items.remove(x)"), ("a.js", "localStorage.removeItem('x')"), ("a.vue", "<h1>Payment details for you</h1>")]


class Sensitive(unittest.TestCase):
    def test_each_code_is_seen_in_each_language(self):
        for code, lines in HARM.items():
            for path, text in lines:
                with self.subTest(code=code, line=text):
                    found = [c for c, _ in ts.in_line(path, text)] + [c for c, r in ts.PATHS.items() if r.search(path)]
                    self.assertIn(code, found)

    def test_a_plain_ui_or_text_line_is_not_sensitive(self):
        for path, text in PLAIN:
            with self.subTest(line=text):
                self.assertEqual(ts.in_line(path, text), [])


class Command(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.repo = Path(t.name)
        self.git("init", "-q", "-b", "main")
        self.base = self.commit({"app.py": "a = 1\nrequire_admin(user)\n"})

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.test", "-c", "user.name=t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def run_it(self, head, *extra):
        r = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(self.repo), "--base", self.base, "--head", head, *extra], capture_output=True, text=True)
        return r.returncode, r.stdout.splitlines(), r.stderr

    def test_a_removed_guard_counts_and_a_file_shows_three_hits(self):
        head = self.commit({"app.py": "a = 1\n" + "os.remove(p)\n" * 5, "tests/test_a.py": "os.remove(p)\n", "README.md": "rm -rf x\n"})
        code, out, _ = self.run_it(head)
        self.assertEqual(code, 3)
        self.assertEqual(out, ["SENSITIVE: ACCESS app.py:2 | removed: admin", *[f"SENSITIVE: DELETE app.py:{n} | os.remove" for n in (2, 3, 4)],
                               "SENSITIVE: DELETE app.py ... and 2 more", "SENSITIVE: YES (DELETE, ACCESS)"])
        self.assertEqual(self.run_it(head, "--paths", "README.md")[:2], (0, ["SENSITIVE: NO"]))

    def test_context_lines_the_config_adds_do_not_hide_a_later_file(self):
        self.base = self.commit({"a.md": "1\n2\n3\n4\n5\n", "b.py": "x = 1\n"})
        head = self.commit({"a.md": "one\n2\n3\n4\nfive\n", "b.py": "os.remove(p)\n"})
        self.git("config", "diff.interHunkContext", "5")
        self.assertIn("SENSITIVE: DELETE b.py:1 | os.remove", self.run_it(head)[1])

    def test_a_changed_file_mode_is_access(self):
        self.base = self.commit({"s.sh": "echo\n"})
        self.git("update-index", "--chmod=+x", "s.sh")
        self.git("commit", "-q", "-m", "mode")
        self.assertEqual(self.run_it("HEAD")[:2], (3, ["SENSITIVE: ACCESS s.sh:1 | file mode 100644 to 100755", "SENSITIVE: YES (ACCESS)"]))

    def test_a_secret_is_never_printed(self):
        head = self.commit({"app.py": "a = 1\nrequire_admin(user)\napi_key = 'hunter2'\n"})
        self.assertNotIn("hunter2", "\n".join(self.run_it(head)[1]))

    def test_a_git_error_is_exit_2(self):
        code, out, err = self.run_it("nope")
        self.assertEqual((code, out), (2, []))
        self.assertIn("count the change as sensitive", err)


if __name__ == "__main__":
    unittest.main()
