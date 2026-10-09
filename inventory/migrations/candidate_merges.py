"""Additive, idempotent merge journal migration; photos and secrets stay in their owners."""


def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS candidate_merges(
        id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id),
        candidate_id TEXT NOT NULL, item_id TEXT NOT NULL REFERENCES items(id),
        history_id INTEGER NOT NULL REFERENCES history(id),
        attribute_history_id INTEGER, undo_attribute_history_id INTEGER, item_version INTEGER NOT NULL,
        attribute_version INTEGER NOT NULL, reverted INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL)''')
    conn.execute('CREATE INDEX IF NOT EXISTS candidate_merges_item ON candidate_merges(item_id)')
