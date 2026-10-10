"""Issue #58: retire project-only tables, preserving physical stock and its history.

Standalone maintenance compatibility entry point: manage.py remove-projects.
Versioned startup never silently drops tables; migrate --legacy also retires them.
"""
from contextlib import closing
from pathlib import Path
import sqlite3
from inventory.backups import snapshot


TABLES = ('stock_commitments', 'stock_consumption', 'stock_movements', 'project_schema', 'projects')


def retirement_plan(conn):
    existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts = {}
    for table in TABLES:
        if table in existing:
            # inventory-sql: allow-dynamic stock_commitments,stock_consumption,stock_movements,project_schema,projects -- fixed TABLES tuple only
            counts[table] = conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
    return counts


def _backup(database):
    return snapshot(database, prefix='before-remove-projects')


def migrate(data, *, dry_run=False):
    """Back up a locked, committed snapshot before atomically dropping old tables.

    The backup uses a separate read connection while BEGIN IMMEDIATE prevents
    competing writes. No photos, item rows, histories, receipts or transfer events
    change. A backup failure aborts the migration; dry-run opens read-only.
    """
    database = Path(data).resolve() / 'inventory.sqlite3'
    result = {'migration': 'remove_projects', 'dry_run': dry_run, 'tables': {},
              'backup': None, 'applied': False}
    if not database.exists():
        return result
    mode = 'ro' if dry_run else 'rw'
    with closing(sqlite3.connect(database.as_uri() + f'?mode={mode}', uri=True, timeout=20)) as conn:
        conn.execute('PRAGMA foreign_keys=ON')
        with conn:
            if dry_run:
                conn.execute('BEGIN')
            else:
                conn.execute('BEGIN IMMEDIATE')
            result['tables'] = retirement_plan(conn)
            if dry_run or not result['tables']:
                return result
            result['backup'] = _backup(database)
            for table in result['tables']:
                # inventory-sql: allow-dynamic stock_commitments,stock_consumption,stock_movements,project_schema,projects -- fixed TABLES tuple in foreign-key dependency order
                conn.execute(f'DROP TABLE {table}')
            if conn.execute('PRAGMA foreign_key_check').fetchone() is not None:
                raise sqlite3.IntegrityError('项目下线迁移后外键检查失败')
            result['applied'] = True
    return result
