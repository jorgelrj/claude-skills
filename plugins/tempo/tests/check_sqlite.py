"""Fail when this Python's SQLite has the WAL-reset bug. CI runs it before the suite.

    uv run python plugins/tempo/tests/check_sqlite.py

The bug is fixed in 3.51.3 and later, and in the 3.50.7 and 3.44.6 backports.
"""
import platform
import sqlite3
import sys
from pathlib import Path

# the workflow runs this file alone, so it finds the rule from its own path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_python  # noqa: E402


def accepts(version):
    """Whether a (major, minor, patch) SQLite has the fix."""
    return not tempo_python.affected(version)


def main():
    version = sqlite3.sqlite_version_info
    print("python %s sqlite %d.%d.%d" % (platform.python_version(), *version))
    if accepts(version):
        return 0
    print("this SQLite has the WAL-reset bug: use 3.51.3 or later, 3.50.7 or 3.44.6")
    return 1


if __name__ == "__main__":
    sys.exit(main())
