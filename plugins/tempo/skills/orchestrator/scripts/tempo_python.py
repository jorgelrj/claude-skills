"""Which Python may open the store. Standard library only; it imports no other TEMPO module."""
import sqlite3  # noqa: F401  (its sqlite_version_info is what affected() is asked about)


def affected(version):
    """Whether the SQLite of this version tuple has the WAL-reset bug (https://www.sqlite.org/wal.html section 11).

    3.51.3 and later have the fix, and so do the backports from 3.50.7 and 3.44.6. A version before 3.7.0 has no WAL
    mode and counts as affected."""
    return not (version >= (3, 51, 3) or (3, 50, 7) <= version < (3, 51) or (3, 44, 6) <= version < (3, 45))
