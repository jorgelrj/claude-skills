"""Source scans that guard the store.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import ast
import re
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_db  # noqa: E402

# A string that reads as a statement, wherever it stands. In a file that imports tempo_db every string counts, so a
# clause that is joined to a statement is read too.
STATEMENT = re.compile(r"^\s*(SELECT\s.+?\sFROM\b|SELECT\s+[\w*]+\s*\(|INSERT\s+(OR\s+\w+\s+)?INTO\b|UPDATE\s+\w+\s+SET\b|"
                       r"DELETE\s+FROM\b|CREATE\s+(UNIQUE\s+)?(TABLE|INDEX|TRIGGER)\b|ALTER\s+TABLE\b|"
                       r"DROP\s+(TABLE|INDEX)\b|PRAGMA\s|REPLACE\s+INTO\b|WITH\s+\w+\s+AS\b)", re.I | re.S)
NOT_PORTABLE = re.compile(r"\bPRAGMA\b|\browid\b|\bAUTOINCREMENT\b|\bINSERT\s+OR\b|\bjson_extract\b|\bdatetime\s*\(", re.I)


def strings(source):
    """(line, text) of every string outside class SqliteBackend and docstrings. An f-string is one text."""
    def walk(node):
        if isinstance(node, ast.ClassDef) and node.name == "SqliteBackend":
            return
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # a docstring
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr):
            yield node.lineno, "".join(v.value if isinstance(v, ast.Constant) else "?" for v in node.values)
        else:
            for child in ast.iter_child_nodes(node):
                yield from walk(child)

    return walk(ast.parse(source))


def uses_the_store(source):
    for node in ast.walk(ast.parse(source)):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module] if isinstance(node, ast.ImportFrom) else []
        if "tempo_db" in names:
            return True
    return False


def not_portable(source, name=""):
    every = name == "tempo_db.py" or uses_the_store(source)
    return [(line, text) for line, text in strings(source)
            if (every or STATEMENT.match(text)) and NOT_PORTABLE.search(text)]


class PortableSql(unittest.TestCase):
    def test_every_statement_outside_the_sqlite_backend_is_portable(self):
        scripts = [p for folder in ("skills", "hooks") for p in sorted((PLUGIN / folder).rglob("*.py"))]
        self.assertIn("tempo_db.py", [p.name for p in scripts])
        found = [f"{p.name}:{line}: {text}" for p in scripts
                 for line, text in not_portable(p.read_text(encoding="utf-8"), p.name)]
        self.assertEqual(found, [])

    def test_the_scan_reads_the_schema(self):
        source = (PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_db.py").read_text(encoding="utf-8")
        self.assertIn("parent_uid TEXT", [t for _, t in strings(source)])

    def test_every_migration_statement_is_portable(self):
        statements = [s for m in tempo_db.MIGRATIONS for s in m.sql]
        self.assertTrue(statements)
        self.assertEqual([s for s in statements if NOT_PORTABLE.search(s)], [])

    def test_the_scan_finds_each_form(self):
        for bad in ("PRAGMA user_version", "SELECT rowid FROM t", "CREATE TABLE t (a INTEGER PRIMARY KEY AUTOINCREMENT)",
                    "INSERT OR REPLACE INTO t (a) VALUES (?)", "SELECT json_extract(a, '$.b') FROM t",
                    "UPDATE t SET a = datetime('now')", "select rowid from t"):
            with self.subTest(bad):
                self.assertEqual(len(not_portable(f"x = {bad!r}")), 1)
                self.assertEqual(len(not_portable(f"db.run(f{bad!r})")), 1)
        self.assertEqual(len(not_portable("import tempo_db\nx = ' ORDER BY rowid'")), 1)
        self.assertEqual(len(not_portable("x = ' ORDER BY rowid'", "tempo_db.py")), 1)

    def test_the_scan_leaves_the_backend_prose_and_python_alone(self):
        for fine in ("class SqliteBackend:\n    def f(self):\n        self.con.execute('PRAGMA foreign_keys = ON')",
                     "def f():\n    'PRAGMA is for SqliteBackend'", "x = 'the rowid is not used'",
                     "import datetime\nx = datetime.datetime(2026, 1, 1)", "x = 'SELECT a FROM t WHERE b = ?'"):
            with self.subTest(fine):
                self.assertEqual(not_portable(fine), [])


if __name__ == "__main__":
    unittest.main()
