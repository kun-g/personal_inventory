"""Additive audit columns only; the versioned migration runner is a later step."""


def migrate(conn, *, tables=('history', 'location_history', 'showcase_history'), receipts=True):
    if not set(tables) <= {'history', 'location_history', 'showcase_history'}:
        raise ValueError('unknown audit table')
    for table in tables:
        # inventory-sql: allow-dynamic history,location_history,showcase_history,operations -- fixed audit table and column names only
        columns = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
        if not columns:
            continue
        if 'actor' not in columns:
            # inventory-sql: allow-dynamic history,location_history,showcase_history,operations -- fixed audit table and column names only
            conn.execute(f"ALTER TABLE {table} ADD COLUMN actor TEXT NOT NULL DEFAULT 'web'")
            # inventory-sql: allow-dynamic history,location_history,showcase_history,operations -- fixed audit table and column names only
            conn.execute(f"UPDATE {table} SET actor='mcp' WHERE reason LIKE '[agent] %'")
        if 'operation_id' not in columns:
            # inventory-sql: allow-dynamic history,location_history,showcase_history,operations -- fixed audit table and column names only
            conn.execute(f'ALTER TABLE {table} ADD COLUMN operation_id TEXT')
    if not receipts:
        return
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(operations)')}
    if columns:
        for column in ('actor', 'reason'):
            if column not in columns:
                # inventory-sql: allow-dynamic history,location_history,showcase_history,operations -- fixed audit table and column names only
                conn.execute(f'ALTER TABLE operations ADD COLUMN {column} TEXT')
