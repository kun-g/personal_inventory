"""Physical stock transfers and composite history boundaries owned by items."""


def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS stock_item_events(
        item_id TEXT NOT NULL REFERENCES items(id), version INTEGER NOT NULL,
        history_id INTEGER REFERENCES history(id), operation_id TEXT NOT NULL,
        actor TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(item_id,version))''')
    conn.execute('''CREATE TABLE IF NOT EXISTS stock_transfers(
        operation_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES items(id),
        target_id TEXT NOT NULL REFERENCES items(id), quantity REAL NOT NULL CHECK(quantity>0),
        unit TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL)''')
