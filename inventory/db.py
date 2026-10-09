"""SQLite connections and write transactions."""
from contextlib import contextmanager
import sqlite3


def connect(path, *, timeout=20):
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
