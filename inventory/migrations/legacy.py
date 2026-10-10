"""Frozen compatibility upgrade for backups predating user_version (#64).

Only migrate --legacy invokes this code. Future schema changes belong in a new
numbered file, never in this historical column map.
"""
import re

from inventory.migrations.remove_projects import TABLES
from inventory.migrations.runner import statements

ADDITIONS = {
    'locations': [('version', 'INTEGER NOT NULL DEFAULT 1'),
                  ('archived', 'INTEGER NOT NULL DEFAULT 0'),
                  ('is_system', 'INTEGER NOT NULL DEFAULT 0'), ('system_type', 'TEXT')],
    'items': [('usage_frequency', 'TEXT')],
    'operations': [('actor', 'TEXT'), ('reason', 'TEXT')],
    'history': [('actor', "TEXT NOT NULL DEFAULT 'web'"), ('operation_id', 'TEXT')],
    'location_history': [('actor', "TEXT NOT NULL DEFAULT 'web'"), ('operation_id', 'TEXT')],
    'showcase_history': [('actor', "TEXT NOT NULL DEFAULT 'web'"), ('operation_id', 'TEXT')],
    'photo_jobs': [('origin', "TEXT NOT NULL DEFAULT 'user' CHECK(origin IN ('user','reference','generated'))")],
    'batches': [('source_item_id', 'TEXT'), ('attempts', 'INTEGER NOT NULL DEFAULT 0'),
                ('retry_at', 'REAL'), ('error', 'TEXT'), ('note', "TEXT NOT NULL DEFAULT ''"),
                ('photo_notes', "TEXT NOT NULL DEFAULT '{}'"), ('dismissed_links', "TEXT NOT NULL DEFAULT '[]'")],
    'showcase_jobs': [('started_at', 'REAL')],
    'location_audit_lines': [('usage_before', 'TEXT'), ('usage_after', 'TEXT')],
}


def upgrade(conn, baseline):
    existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in TABLES:
        if table in existing:
            # inventory-sql: allow-dynamic stock_commitments,stock_consumption,stock_movements,project_schema,projects -- frozen retired tables in foreign-key dependency order
            conn.execute(f'DROP TABLE {table}')
    schema = list(statements(baseline.read_text(encoding='utf-8')))
    for sql in schema:
        match = re.match(r'CREATE TABLE (\w+)\(', sql)
        if match and match[1] not in existing:
            # Only trusted CREATE statements from the frozen baseline.
            conn.execute(sql)
    for table, additions in ADDITIONS.items():
        columns = {row[1] for row in conn.execute(f'PRAGMA table_info({table})')}
        for column, definition in additions:
            if column in columns:
                continue
            # inventory-sql: allow-dynamic locations,items,operations,history,location_history,showcase_history,photo_jobs,batches,showcase_jobs,location_audit_lines -- frozen ADDITIONS column map
            conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
            if column == 'actor' and table in ('history', 'location_history', 'showcase_history'):
                # inventory-sql: allow-dynamic history,location_history,showcase_history -- frozen audit backfill preserves existing actor values
                conn.execute(f"UPDATE {table} SET actor='mcp' WHERE reason LIKE '[agent] %'")
    conn.execute('INSERT OR IGNORE INTO item_showcases(item_id,updated_at) SELECT id,created_at FROM items')
    objects = {row[0] for row in conn.execute('SELECT name FROM sqlite_master')}
    for sql in schema:
        match = re.match(r'CREATE (?:INDEX|TRIGGER) (\w+)\b', sql)
        if match and match[1] not in objects:
            # Only trusted index/trigger statements from the frozen baseline.
            conn.execute(sql)
