"""Additive audit columns only; the versioned migration runner is a later step."""


def migrate(conn):
    for table in ('history', 'location_history', 'showcase_history'):
        columns = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
        if not columns:
            continue
        if 'actor' not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN actor TEXT NOT NULL DEFAULT 'web'")
            conn.execute(f"UPDATE {table} SET actor='mcp' WHERE reason LIKE '[agent] %'")
        if 'operation_id' not in columns:
            conn.execute(f'ALTER TABLE {table} ADD COLUMN operation_id TEXT')
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(operations)')}
    if columns:
        for column in ('actor', 'reason'):
            if column not in columns:
                conn.execute(f'ALTER TABLE operations ADD COLUMN {column} TEXT')
