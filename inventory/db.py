"""SQLite connections and write transactions."""
from contextlib import contextmanager
import sqlite3


def connect(path, *, timeout=20, readonly=False):
    if readonly:
        from pathlib import Path
        conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(path, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


@contextmanager
def immediate(conn):
    """Commit on success, roll back on any exception; take the write lock up front."""
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        yield conn


def migrate(path, *, dry_run=False, legacy=False):
    """Explicit schema upgrade; ordinary connections never migrate or recover jobs."""
    from inventory.migrations.runner import migrate as run
    return run(path, dry_run=dry_run, legacy=legacy)
