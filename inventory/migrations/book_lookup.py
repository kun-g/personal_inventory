"""Additive F11 schema; startup only, until the versioned migration runner lands."""


def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS book_lookups(
        id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
        isbn TEXT NOT NULL, item_version INTEGER NOT NULL, attribute_version INTEGER NOT NULL,
        result TEXT NOT NULL, created_at TEXT NOT NULL)''')
    conn.commit()
