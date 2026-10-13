"""Retirement migration: backup-before-drop, rollback, repeat startup, route removal."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from app import create_app
from inventory.migrations import remove_projects
from inventory.db import migrate
from test_migrations import assert_rejected_unchanged, assert_baseline
from test_app import H, app, client, location, uid
from stock_helpers import make_item


def tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def rows(conn):
    return {name: conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
            for name in tables(conn) if not name.startswith('sqlite_')}


@pytest.fixture
def legacy(app, client, location):
    item = make_item(client, location, quantity=5)
    path = app.config['DATA_DIR']
    with sqlite3.connect(path / 'inventory.sqlite3') as conn:
        conn.executescript('''
            PRAGMA user_version=0;
            DROP TABLE IF EXISTS batch_seed_fingerprints;
            DROP TABLE IF EXISTS live_recording_batches;
            DROP TABLE IF EXISTS live_captures;
            DROP TABLE IF EXISTS live_backfill_jobs;
            DROP TABLE IF EXISTS live_recording_segments;
            DROP TABLE IF EXISTS live_recordings;
            DROP TABLE IF EXISTS digital_history;
            DROP TABLE IF EXISTS digital_charges;
            DROP TABLE IF EXISTS digital_phones;
            DROP TABLE IF EXISTS digital_holdings;
            DROP TABLE IF EXISTS item_purchase_links;
            DROP TABLE IF EXISTS item_purchases;
            DROP TABLE IF EXISTS purchase_reference_history;
            DROP TABLE IF EXISTS purchase_lines;
            DROP TABLE IF EXISTS purchase_orders;
            CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE stock_commitments(project_id TEXT REFERENCES projects(id), item_id TEXT REFERENCES items(id), bucket TEXT, quantity REAL);
            CREATE TABLE stock_consumption(project_id TEXT REFERENCES projects(id), item_id TEXT REFERENCES items(id), quantity REAL);
            CREATE TABLE stock_movements(id INTEGER PRIMARY KEY, project_id TEXT REFERENCES projects(id), item_id TEXT REFERENCES items(id));
            CREATE TABLE project_schema(version INTEGER PRIMARY KEY);
            INSERT INTO project_schema VALUES(1);
            INSERT INTO projects VALUES('legacy-project','旧项目');
        ''')
        for table in ('stock_commitments', 'stock_consumption', 'stock_movements'):
            if table == 'stock_commitments':
                conn.execute('INSERT INTO stock_commitments VALUES(?,?,?,?)', ('legacy-project', item['id'], 'reserved', 1))
            elif table == 'stock_consumption':
                conn.execute('INSERT INTO stock_consumption VALUES(?,?,?)', ('legacy-project', item['id'], 1))
            else:
                conn.execute('INSERT INTO stock_movements VALUES(?,?,?)', (1, 'legacy-project', item['id']))
        # Shared events/transfers must survive, including older movement history.
        history = conn.execute('SELECT id FROM history WHERE item_id=?', (item['id'],)).fetchone()[0]
        conn.execute('INSERT INTO stock_item_events VALUES(?,?,?,?,?,?)', (item['id'], 1, history, uid(), 'web', 'item.move'))
        conn.execute('INSERT INTO stock_transfers VALUES(?,?,?,?,?,?,?,?)', (uid(), item['id'], item['id'], 1, '块', 'web', '历史移动', '2026-10-10'))
    return path


def test_dry_run_is_read_only_and_apply_keeps_other_data_with_exact_backup(legacy):
    database = legacy / 'inventory.sqlite3'
    with sqlite3.connect(database) as conn:
        before = rows(conn)
    preview = remove_projects.migrate(legacy, dry_run=True)
    assert preview['tables'] == {table: 1 for table in remove_projects.TABLES}
    assert not preview['applied'] and preview['backup'] is None
    assert not (legacy / 'backups').exists()
    with sqlite3.connect(database) as conn:
        assert rows(conn) == before
    result = remove_projects.migrate(legacy)
    assert result['applied'] and result['tables'] == preview['tables']
    backup = Path(result['backup'])
    assert backup.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(backup) as conn:
        assert rows(conn) == before
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    with sqlite3.connect(database) as conn:
        assert rows(conn) == {name: value for name, value in before.items() if name not in remove_projects.TABLES}
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    assert not remove_projects.migrate(legacy)['applied']
    assert len(list((legacy / 'backups').glob('*.sqlite3'))) == 1


def test_backup_failure_does_not_drop_tables_or_startup_modify_db(legacy, monkeypatch):
    with sqlite3.connect(legacy / 'inventory.sqlite3') as conn:
        before = rows(conn)
    def fail(_):
        raise OSError('backup disk full')
    monkeypatch.setattr(remove_projects, '_backup', fail)
    assert_rejected_unchanged(legacy)
    with pytest.raises(OSError, match='disk full'):
        remove_projects.migrate(legacy)
    with sqlite3.connect(legacy / 'inventory.sqlite3') as conn:
        assert rows(conn) == before


def test_late_drop_failure_rolls_back_all_tables_and_preserves_backup(legacy):
    with sqlite3.connect(legacy / 'inventory.sqlite3') as conn:
        conn.executescript('''CREATE TABLE external_reference(project_id TEXT REFERENCES projects(id));
                              INSERT INTO external_reference VALUES('legacy-project');''')
        before = rows(conn)
    with pytest.raises(sqlite3.IntegrityError):
        remove_projects.migrate(legacy)
    with sqlite3.connect(legacy / 'inventory.sqlite3') as conn:
        assert rows(conn) == before
    backup = next((legacy / 'backups').glob('*.sqlite3'))
    with sqlite3.connect(backup) as conn:
        assert rows(conn) == before


def test_startup_migrates_once_and_never_recreates_projects(legacy):
    assert_rejected_unchanged(legacy)
    database = legacy / 'inventory.sqlite3'
    with sqlite3.connect(database) as conn:
        before = rows(conn)
    preview = migrate(database, legacy=True, dry_run=True)
    assert preview['retired_tables'] == {table: 1 for table in remove_projects.TABLES}
    assert preview['rehearsal']['success'] is True
    assert preview['applied'] == [] and preview['backup'] is None
    with sqlite3.connect(database) as conn:
        assert rows(conn) == before
    assert not (legacy / 'backups').exists()
    result = migrate(database, legacy=True)
    assert result['retired_tables'] == preview['retired_tables']
    assert_baseline(legacy / 'inventory.sqlite3')
    create_app(legacy, password='test-password', testing=True)
    create_app(legacy, password='test-password', testing=True)
    with sqlite3.connect(legacy / 'inventory.sqlite3') as conn:
        assert not set(remove_projects.TABLES) & tables(conn)
        assert {'stock_transfers', 'stock_item_events'} <= tables(conn)
    assert len(list((legacy / 'backups').glob('*.sqlite3'))) == 1


def test_cli_requires_explicit_mode_and_data_and_does_not_start_app(legacy):
    command = [sys.executable, 'manage.py', 'remove-projects', '--data', str(legacy)]
    result = subprocess.run(command + ['--dry-run'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['tables']['projects'] == 1
    assert not (legacy / 'backups').exists()
    assert subprocess.run(command, capture_output=True).returncode != 0
    assert subprocess.run([sys.executable, 'manage.py', 'remove-projects', '--apply'], capture_output=True).returncode != 0
    result = subprocess.run(command + ['--apply'], capture_output=True, text=True)
    assert result.returncode == 0 and json.loads(result.stdout)['applied']


def test_new_database_has_no_project_tables_and_detail_has_no_availability(app, client, location):
    item = make_item(client, location)
    detail = client.get(f"/api/items/{item['id']}")
    assert detail.status_code == 200 and detail.json == item
    with app.app_context():
        assert not set(remove_projects.TABLES) & tables(app.db())
    assert not (app.config['DATA_DIR'] / 'backups').exists()


@pytest.mark.parametrize('prefix', ['/api', '/api/agent'])
def test_removed_project_routes_are_not_registered(app, client, prefix):
    project, item = uid(), uid()
    for path in (f'{prefix}/projects', f'{prefix}/projects/{project}',
                 f'{prefix}/projects/{project}/stock', f'{prefix}/items/{item}/availability'):
        assert client.get(path).status_code == 404
        assert client.post(path, headers=H, json={}).status_code == 404
    assert not any('projects' in rule.rule or 'availability' in rule.rule for rule in app.url_map.iter_rules())
