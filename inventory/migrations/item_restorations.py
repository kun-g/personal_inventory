"""Add explicit undo ancestry without changing or inferring old audit records."""


def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS item_version_restorations(
        item_id TEXT NOT NULL REFERENCES items(id), entity TEXT NOT NULL,
        version INTEGER NOT NULL, restored_version INTEGER NOT NULL,
        PRIMARY KEY(item_id,entity,version),
        CHECK(entity IN ('item','attributes')),
        CHECK(restored_version >= 0 AND restored_version < version))''')
