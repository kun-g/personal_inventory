"""Version adoption preserves an existing store; explicit upgrades are recoverable."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile

import pytest

from app import create_app
from inventory.db import connect, migrate
from inventory.migrations import runner
from inventory.migrations.schema import compare_baseline
from manage import backup, import_from_directory, restore

CURRENT_MIGRATIONS = [
    '0001_baseline.sql', '0002_live_recordings.sql', '0003_live_backfill.sql',
    '0004_purchase_references.sql', '0005_live_recording_batches.sql',
    '0006_batch_seed_fingerprints.sql',
    '0007_item_purchase_links.sql',
    '0008_digital_holdings.sql',
]
LATER_OBJECTS = {
    'purchase_orders', 'purchase_lines', 'purchase_lines_order', 'purchase_reference_history',
    'purchase_reference_history_entity',
    'item_purchases', 'item_purchases_item', 'item_purchases_line',
    'item_purchase_links', 'item_purchase_links_item', 'item_purchase_links_line',
    'live_recordings', 'live_recording_segments', 'live_recordings_batch', 'live_recordings_purge',
    'live_backfill_jobs', 'live_captures', 'live_recording_batches',
    'batch_seed_fingerprints',
    'digital_holdings', 'digital_holdings_status', 'digital_phones', 'digital_charges',
    'digital_charges_holding', 'digital_history', 'digital_history_holding',
}

# Captured from origin/main 1961c7e's unmodified create_app, before this refactor.
OLD_SCHEMA = Path(__file__).parent / 'fixtures' / 'pre_versioned_schema.sql'


def state(database):
    with closing(connect(database, readonly=True)) as conn:
        schema = [tuple(r) for r in conn.execute('SELECT * FROM sqlite_master ORDER BY type,name')]
        rows = {r[1]: sorted([tuple(row) for row in conn.execute(f'SELECT * FROM "{r[1]}"')], key=repr)
                for r in schema if r[0] == 'table'}
        return schema, rows, conn.execute('PRAGMA user_version').fetchone()[0]


def assert_baseline(database):
    """Fully migrated stores keep the baseline objects and add later migrations."""
    with closing(connect(database, readonly=True)) as conn:
        report = compare_baseline(conn, runner.migration_files()[0])
        assert set(report['problems']) == LATER_OBJECTS
        assert conn.execute('PRAGMA user_version').fetchone()[0] == len(runner.migration_files())


def assert_previous_rows(before, after):
    for name, rows in before[1].items():
        assert after[1][name] == rows, name


def assert_rejected_unchanged(data):
    database = data / 'inventory.sqlite3'
    before = state(database)
    with pytest.raises(ValueError, match='--legacy'):
        create_app(data, password='test', testing=True)
    assert state(database) == before
    with pytest.raises(ValueError, match='--legacy'):
        migrate(database)
    assert state(database) == before


def test_normal_dry_run_reports_legacy_structure_as_json_without_writes(old_store):
    with sqlite3.connect(old_store) as conn:
        conn.execute('DROP TABLE book_lookups')
    before = state(old_store)
    plan = migrate(old_store, dry_run=True)
    assert plan['legacy_objects'] and '--legacy' in plan['validation_error']
    assert plan['applied'] == [] and plan['backup'] is None
    run = subprocess.run([sys.executable, 'manage.py', 'migrate', '--dry-run', '--data', str(old_store.parent)],
                         capture_output=True, text=True)
    assert run.returncode == 1 and not run.stderr
    assert json.loads(run.stdout) == plan
    assert state(old_store) == before and not (old_store.parent / 'backups').exists()


@pytest.fixture
def old_store(tmp_path):
    database = tmp_path / 'data' / 'inventory.sqlite3'
    database.parent.mkdir()
    with sqlite3.connect(database) as conn:
        conn.executescript(OLD_SCHEMA.read_text())
        conn.execute("INSERT INTO locations(id,code,name,created_at) VALUES('loc','BOX','测试盒','old')")
        conn.execute("""INSERT INTO items(id,name,location_id,precision,unit,created_at,updated_at)
                        VALUES('item','测试物品','loc','unknown','件','old','old')""")
        conn.execute("INSERT INTO photo_jobs(id,original,status) VALUES('photo','original.jpg','running')")
        conn.execute("""INSERT INTO history(item_id,after_json,reason,created_at,actor)
                        VALUES('item','{}','[agent] 旧操作','old','mcp')""")
    return database


def test_baseline_matches_pre_refactor_schema_and_preserves_all_rows(old_store, tmp_path):
    before = state(old_store)
    result = migrate(old_store)
    after = state(old_store)
    assert after[2] == len(CURRENT_MIGRATIONS)
    assert_previous_rows(before, after)
    assert after[1]['live_recordings'] == [] and after[1]['live_recording_segments'] == []
    assert after[1]['live_backfill_jobs'] == [] and after[1]['live_captures'] == []
    assert after[1]['live_recording_batches'] == []
    assert after[1]['batch_seed_fingerprints'] == []
    assert state(Path(result['backup'])) == before
    assert Path(result['backup']).stat().st_mode & 0o777 == 0o600
    fresh = tmp_path / 'fresh.sqlite3'
    assert migrate(fresh)['backup'] is None
    # rootpage is a physical allocation detail, not part of CREATE SQL.
    logical_schema = lambda path: [(r[0], r[1], r[2], r[4]) for r in state(path)[0]]
    assert logical_schema(fresh) == logical_schema(old_store)
    assert_baseline(fresh)
    again = migrate(old_store)
    assert again['pending'] == again['applied'] == [] and again['backup'] is None
    assert state(old_store) == after
    assert len(list(old_store.parent.glob('backups/*'))) == 1


def test_dry_run_and_readonly_connections_have_no_side_effects(old_store, tmp_path):
    before = state(old_store)
    plan = migrate(old_store, dry_run=True)
    assert plan['pending'] == CURRENT_MIGRATIONS and plan['applied'] == []
    assert state(old_store) == before and not (old_store.parent / 'backups').exists()
    missing = tmp_path / 'absent' / 'inventory.sqlite3'
    assert migrate(missing, dry_run=True)['pending'] == CURRENT_MIGRATIONS
    assert not missing.parent.exists()
    with closing(connect(old_store, readonly=True)) as conn:
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            conn.execute("UPDATE photo_jobs SET status='queued'")


@pytest.mark.parametrize('names', [[], ['0002_gap.sql'], ['0001_a.sql', '0001_b.py'],
                                  ['0001_a.sql', '0003_gap.py'], ['1_bad.sql'],
                                  ['0001_baseline.sql', '0001_baseline.sql.orig']])
def test_migration_numbers_are_unique_contiguous_and_valid(tmp_path, monkeypatch, names):
    for name in names:
        (tmp_path / name).write_text('SELECT 1;')
    monkeypatch.setattr(runner, 'DIRECTORY', tmp_path)
    with pytest.raises(ValueError):
        runner.migration_files()


def test_repository_migration_numbers():
    assert runner.migration_files()[0].name == '0001_baseline.sql'
    with sqlite3.connect(':memory:') as conn:
        assert runner.schema_status(conn)['target_version'] == len(runner.migration_files())


def test_version_four_store_keeps_purchase_rows_and_linked_recording(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / 'inventory' / 'migrations'
    directory = tmp_path / 'migrations'
    directory.mkdir()
    for name in CURRENT_MIGRATIONS[:4]:
        shutil.copyfile(source / name, directory / name)
    monkeypatch.setattr(runner, 'DIRECTORY', directory)
    database = tmp_path / 'data' / 'inventory.sqlite3'
    database.parent.mkdir()
    assert migrate(database)['applied'] == CURRENT_MIGRATIONS[:4]
    with sqlite3.connect(database) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 4
        conn.execute("""INSERT INTO purchase_orders(id,platform,order_number,document,digest,updated_at)
                        VALUES('order','jd','1','{}','digest','2026-10-12T00:00:00')""")
        conn.execute("""INSERT INTO purchase_lines(id,source_order_id,document,digest,updated_at)
                        VALUES('line','order','{}','line-digest','2026-10-12T00:00:00')""")
        conn.execute("""INSERT INTO purchase_reference_history(
                            entity_kind,entity_id,before_json,after_json,actor,reason,created_at)
                        VALUES('order','order',NULL,'{}','web','seed','2026-10-12T00:00:00')""")
        conn.execute("""INSERT INTO live_recordings(
                            id,batch_id,status,slice_mode,started_at,created_at,updated_at)
                        VALUES('rec-linked','batch-1','ready','A','t0','t0','t1')""")
        conn.execute("""INSERT INTO live_recordings(
                            id,batch_id,status,slice_mode,started_at,created_at,updated_at)
                        VALUES('rec-blank','','ready','A','t0','t0','t0')""")
        conn.execute("""INSERT INTO live_recordings(id,status,slice_mode,started_at,created_at,updated_at)
                        VALUES('rec-none','ready','A','t0','t0','t0')""")
    before = state(database)
    shutil.copyfile(source / CURRENT_MIGRATIONS[4], directory / CURRENT_MIGRATIONS[4])
    result = migrate(database)
    after = state(database)
    assert result['applied'] == [CURRENT_MIGRATIONS[4]] and after[2] == 5
    assert_previous_rows(before, after)
    assert after[1]['live_recording_batches'] == [('rec-linked', 'batch-1', 't1')]


def test_main_version_six_store_upgrades_to_purchase_links(tmp_path, monkeypatch):
    """A store built from main's six migrations gains item purchase tables at version 7."""
    source = Path(__file__).resolve().parents[1] / 'inventory' / 'migrations'
    directory = tmp_path / 'migrations'
    directory.mkdir()
    for name in CURRENT_MIGRATIONS[:6]:
        shutil.copyfile(source / name, directory / name)
    monkeypatch.setattr(runner, 'DIRECTORY', directory)
    database = tmp_path / 'data' / 'inventory.sqlite3'
    database.parent.mkdir()
    assert migrate(database)['applied'] == CURRENT_MIGRATIONS[:6]
    with sqlite3.connect(database) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 6
        conn.execute("""INSERT INTO batches(id,photos,location_id,status,created_at,updated_at)
                        VALUES('batch','[]','loc','saved','t','t')""")
        conn.execute("INSERT INTO batch_seed_fingerprints(batch_id,fingerprint) VALUES('batch','fp-1')")
    before = state(database)
    shutil.copyfile(source / CURRENT_MIGRATIONS[6], directory / CURRENT_MIGRATIONS[6])
    result = migrate(database)
    after = state(database)
    assert result['applied'] == [CURRENT_MIGRATIONS[6]] and after[2] == 7
    assert_previous_rows(before, after)
    assert after[1]['batch_seed_fingerprints'] == [('batch', 'fp-1')]
    assert after[1]['item_purchases'] == [] and after[1]['item_purchase_links'] == []


def test_main_version_seven_store_upgrades_to_digital_holdings(tmp_path, monkeypatch):
    """A store built from main's seven migrations gains the digital holding tables at version 8."""
    source = Path(__file__).resolve().parents[1] / 'inventory' / 'migrations'
    directory = tmp_path / 'migrations'
    directory.mkdir()
    for name in CURRENT_MIGRATIONS[:7]:
        shutil.copyfile(source / name, directory / name)
    monkeypatch.setattr(runner, 'DIRECTORY', directory)
    database = tmp_path / 'data' / 'inventory.sqlite3'
    database.parent.mkdir()
    assert migrate(database)['applied'] == CURRENT_MIGRATIONS[:7]
    with sqlite3.connect(database) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 7
        conn.execute("""INSERT INTO batches(id,photos,location_id,status,created_at,updated_at)
                        VALUES('batch','[]','loc','saved','t','t')""")
        conn.execute("INSERT INTO batch_seed_fingerprints(batch_id,fingerprint) VALUES('batch','fp-1')")
    before = state(database)
    shutil.copyfile(source / CURRENT_MIGRATIONS[7], directory / CURRENT_MIGRATIONS[7])
    result = migrate(database)
    after = state(database)
    assert result['applied'] == [CURRENT_MIGRATIONS[7]] and after[2] == 8
    assert_previous_rows(before, after)
    assert all(after[1][table] == [] for table in
               ('digital_holdings', 'digital_phones', 'digital_charges', 'digital_history'))


def migration_directory(tmp_path, monkeypatch, additions):
    directory = tmp_path / 'migrations'
    directory.mkdir()
    shutil.copyfile(OLD_SCHEMA, directory / '0001_baseline.sql')
    for name, content in additions.items():
        (directory / name).write_text(content)
    monkeypatch.setattr(runner, 'DIRECTORY', directory)


def test_sql_and_python_files_run_in_order_and_triggers_are_single_statements(old_store, tmp_path, monkeypatch):
    migration_directory(tmp_path, monkeypatch, {
        '0002_sql.sql': """CREATE TABLE events(value TEXT);
            CREATE TRIGGER log_photo AFTER UPDATE ON photo_jobs BEGIN
                INSERT INTO events VALUES('literal;with;semicolons');
                INSERT INTO events VALUES(new.status);
            END;""",
        '0003_python.py': "def migrate(conn):\n    conn.execute(\"UPDATE photo_jobs SET status='queued'\")\n",
    })
    assert len(migrate(old_store)['applied']) == 3
    with sqlite3.connect(old_store) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 3
        assert conn.execute('SELECT * FROM events').fetchall() == [('literal;with;semicolons',), ('queued',)]


def test_later_migration_failure_rolls_back_all_steps_and_keeps_backup(old_store, tmp_path, monkeypatch):
    before = state(old_store)
    migration_directory(tmp_path, monkeypatch, {
        '0002_first.sql': "ALTER TABLE items ADD COLUMN extra TEXT; UPDATE photo_jobs SET status='queued';",
        '0003_failure.py': "def migrate(conn):\n    conn.execute('CREATE TABLE lost(id)')\n    raise RuntimeError('failed late')\n",
    })
    with pytest.raises(RuntimeError, match='failed late'):
        migrate(old_store)
    assert state(old_store) == before
    assert state(next(old_store.parent.glob('backups/*'))) == before


@pytest.mark.parametrize('escape', ['conn.commit()', 'conn.rollback()',
    'conn.executescript("CREATE TABLE escape(id);")', 'conn.execute("PRAGMA user_version=42")'])
def test_python_migrations_cannot_escape_transaction(old_store, tmp_path, monkeypatch, escape):
    before = state(old_store)
    migration_directory(tmp_path, monkeypatch, {
        '0002_escape.py': 'def migrate(conn):\n    conn.execute("CREATE TABLE tentative(id)")\n    ' + escape + '\n',
    })
    with pytest.raises(sqlite3.DatabaseError, match='authorized'):
        migrate(old_store)
    assert state(old_store) == before


def test_backup_failure_prevents_any_changes(old_store, monkeypatch):
    before = state(old_store)
    def fail(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(runner, 'snapshot', fail)
    with pytest.raises(OSError, match='disk full'):
        migrate(old_store)
    assert state(old_store) == before


def test_concurrent_adoption_only_backs_up_and_runs_once(old_store):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(migrate, [old_store, old_store]))
    assert sum(bool(result['applied']) for result in results) == 1
    assert len(list(old_store.parent.glob('backups/*'))) == 1


def test_unknown_future_version_is_rejected_without_changes(old_store):
    with sqlite3.connect(old_store) as conn:
        conn.execute('PRAGMA user_version=99')
    before = state(old_store)
    for dry_run in (True, False):
        with pytest.raises(ValueError, match='版本 99'):
            migrate(old_store, dry_run=dry_run)
    assert state(old_store) == before
    assert not (old_store.parent / 'backups').exists()


def test_legacy_backfills_audits_and_missing_showcases_without_resetting_jobs(old_store):
    with sqlite3.connect(old_store) as conn:
        conn.execute('ALTER TABLE history DROP COLUMN actor')
        conn.execute('ALTER TABLE history DROP COLUMN operation_id')
        conn.execute('DELETE FROM item_showcases')
    assert_rejected_unchanged(old_store.parent)
    before = state(old_store)
    assert migrate(old_store, legacy=True, dry_run=True)['applied'] == []
    assert state(old_store) == before
    result = migrate(old_store, legacy=True)
    assert state(Path(result['backup'])) == before
    assert_baseline(old_store)
    with sqlite3.connect(old_store) as conn:
        assert conn.execute('SELECT actor,operation_id FROM history').fetchall() == [('mcp', None)]
        assert conn.execute('SELECT item_id FROM item_showcases').fetchall() == [('item',)]
        assert conn.execute('SELECT status FROM photo_jobs').fetchone()[0] == 'running'


def test_legacy_failure_rolls_back_column_additions_backfills_and_table_creation(old_store):
    with sqlite3.connect(old_store) as conn:
        # A missing historical core column cannot be repaired by the frozen bridge.
        conn.execute('ALTER TABLE items DROP COLUMN model')
        conn.execute('ALTER TABLE history DROP COLUMN actor')
        conn.execute('DROP TABLE book_lookups')
    before = state(old_store)
    with pytest.raises(ValueError, match='仍不兼容'):
        migrate(old_store, legacy=True)
    assert state(old_store) == before
    assert state(next(old_store.parent.glob('backups/*'))) == before


@pytest.mark.parametrize('original,replacement', [
    ('usage_frequency TEXT', 'usage_frequencyTEXT'),
    ('name TEXT NOT NULL', 'name TEXTNOT NULL'),
    ("identity TEXT NOT NULL DEFAULT 'pending'", "identity TEXT NOT NULL DEFAULT 'confirmed'"),
    ('source TEXT UNIQUE', 'source TEXT'),
    ('location_id TEXT NOT NULL REFERENCES locations(id)', 'location_id TEXT NOT NULL'),
])
def test_baseline_rejects_missing_columns_constraints_and_changed_defaults(tmp_path, original, replacement):
    database = tmp_path / 'inventory.sqlite3'
    with sqlite3.connect(database) as conn:
        conn.executescript(OLD_SCHEMA.read_text().replace(original, replacement, 1))
        conn.execute("INSERT INTO locations(id,code,name,created_at) VALUES('loc','BOX','测试盒','old')")
        conn.execute("""INSERT INTO items(id,name,location_id,precision,unit,created_at,updated_at)
                        VALUES('item','测试物品','loc','unknown','件','old','old')""")
        assert runner.baseline_problems(conn, runner.migration_files()[0])
    before = state(database)
    for action in (lambda: migrate(database),
                   lambda: create_app(tmp_path, password='test', testing=True)):
        with pytest.raises(ValueError):
            action()
        assert state(database) == before
    preview = migrate(database, legacy=True, dry_run=True)
    assert preview['rehearsal']['success'] is False
    assert state(database) == before
    assert not (tmp_path / 'backups').exists()
    with pytest.raises(ValueError):
        migrate(database, legacy=True)
    assert state(database) == before


@pytest.mark.parametrize('original,replacement', [
    ('usage_frequency TEXT', 'usage_frequencyTEXT'),
    ('name TEXT NOT NULL', 'name TEXTNOT NULL'),
    ("identity TEXT NOT NULL DEFAULT 'pending'", "identity TEXT NOT NULL DEFAULT 'confirmed'"),
    ('source TEXT UNIQUE', 'source TEXT'),
    ('location_id TEXT NOT NULL REFERENCES locations(id)', 'location_id TEXT NOT NULL'),
    ('ON location_history(location_id,id)', 'ON location_history(id,location_id)'),
])
def test_parsed_metadata_detects_mismatches_independently_of_sql_text(tmp_path, monkeypatch, original, replacement):
    from inventory.migrations import schema
    with sqlite3.connect(tmp_path / 'inventory.sqlite3') as conn:
        conn.executescript(OLD_SCHEMA.read_text().replace(original, replacement, 1))
        monkeypatch.setattr(schema, '_definition', lambda sql: ())
        assert runner.baseline_problems(conn, runner.migration_files()[0])


@pytest.mark.parametrize('sql,extra', [
    ('CREATE TABLE extra(id); INSERT INTO extra VALUES(7)', '表 extra'),
    ('ALTER TABLE items ADD COLUMN extra TEXT', '列 items.extra'),
    ('CREATE INDEX extra ON items(name)', '索引 extra'),
    ('CREATE VIEW extra AS SELECT id FROM items', '视图 extra'),
    ('CREATE VIEW projects AS SELECT id FROM items', '视图 projects'),
])
def test_unsupported_additions_require_manual_cleanup_before_any_upgrade(old_store, sql, extra):
    with sqlite3.connect(old_store) as conn:
        conn.executescript(sql)
    before = state(old_store)
    for legacy in (False, True):
        with pytest.raises(ValueError, match='人工清理') as error:
            migrate(old_store, legacy=legacy)
        assert extra in str(error.value) and '--legacy' not in str(error.value)
        assert state(old_store) == before
    preview = migrate(old_store, legacy=True, dry_run=True)
    assert preview['extra_objects'] == [extra]
    assert not preview['rehearsal']['success'] and '人工清理' in preview['rehearsal']['error']
    assert state(old_store) == before and not (old_store.parent / 'backups').exists()


def test_legacy_preview_rehearses_data_constraints_and_reports_failure(old_store, monkeypatch):
    from inventory.migrations import legacy
    with sqlite3.connect(old_store) as conn:
        conn.execute('ALTER TABLE history DROP COLUMN actor')
    before = state(old_store)
    original = legacy.upgrade
    def fail_after_backfill(conn, baseline):
        original(conn, baseline)
        conn.execute("INSERT INTO locations(id,code,name,created_at) VALUES('new','BOX','冲突','now')")
    monkeypatch.setattr(legacy, 'upgrade', fail_after_backfill)
    preview = migrate(old_store, legacy=True, dry_run=True)
    assert preview['rehearsal']['success'] is False
    assert 'UNIQUE constraint failed' in preview['rehearsal']['error']
    assert state(old_store) == before
    assert not (old_store.parent / 'backups').exists()


def test_legacy_preview_cli_reports_failed_rehearsal_and_returns_nonzero(old_store):
    with sqlite3.connect(old_store) as conn:
        conn.execute('ALTER TABLE items DROP COLUMN model')
    before = state(old_store)
    result = subprocess.run([sys.executable, 'manage.py', 'migrate', '--data', str(old_store.parent),
                             '--legacy', '--dry-run'], capture_output=True, text=True)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report['rehearsal']['success'] is False and '仍不兼容' in report['rehearsal']['error']
    assert report['applied'] == [] and report['backup'] is None
    assert state(old_store) == before and not (old_store.parent / 'backups').exists()


def test_legacy_preview_of_absent_database_does_not_create_directory(tmp_path):
    database = tmp_path / 'absent' / 'inventory.sqlite3'
    result = migrate(database, legacy=True, dry_run=True)
    assert result['rehearsal'] == dict(success=True, applied=CURRENT_MIGRATIONS, error=None)
    assert not database.parent.exists()


def test_legacy_accepts_actual_snapshot_schema_with_historical_column_order(tmp_path):
    # Schema only, no private inventory values: copied by the worktree setup hook.
    database = tmp_path / 'inventory.sqlite3'
    with sqlite3.connect(database) as conn:
        conn.executescript(OLD_SCHEMA.with_name('pre_versioned_snapshot_schema.sql').read_text())
        conn.execute('ALTER TABLE batches DROP COLUMN note')
    assert_rejected_unchanged(tmp_path)
    migrate(database, legacy=True)
    assert_baseline(database)


def test_job_recovery_only_runs_when_workers_explicitly_start(old_store):
    migrate(old_store)
    with sqlite3.connect(old_store) as conn:
        conn.execute("""INSERT INTO batches(id,photos,location_id,status,created_at,updated_at)
                        VALUES('batch','[]','loc','running','old','old')""")
        conn.execute("""INSERT INTO batch_feedback(id,batch_id,candidate_ids,opinion,status,source,created_at,updated_at)
                        VALUES('feedback','batch','[]','opinion','running','[]','old','old')""")
        conn.execute("""INSERT INTO recognition_jobs(id,item_id,version,photos,status,model,created_at,updated_at)
                        VALUES('recognition','item',1,'[]','running','test','old','old')""")
        conn.execute("INSERT INTO showcase_jobs(photo_id,status,background,started_at) VALUES('photo','running','light',1)")
    tables = ('photo_jobs', 'batches', 'batch_feedback', 'recognition_jobs', 'showcase_jobs')
    def statuses():
        with sqlite3.connect(old_store) as conn:
            return [conn.execute(f'SELECT status FROM {table}').fetchone()[0] for table in tables]
    assert migrate(old_store)['applied'] == []
    create_app(old_store.parent, password='test', testing=True)
    assert statuses() == ['running'] * len(tables)
    create_app(old_store.parent, password='test', testing=True, start_workers=True)
    assert statuses() == ['queued'] * len(tables)
    with sqlite3.connect(old_store) as conn:
        assert conn.execute('SELECT started_at FROM showcase_jobs').fetchone()[0] is None


def test_legacy_cli_failure_and_explicit_apply(old_store):
    with sqlite3.connect(old_store) as conn:
        conn.execute('ALTER TABLE batches DROP COLUMN note')
    before = state(old_store)
    command = [sys.executable, 'manage.py', 'migrate', '--data', str(old_store.parent)]
    refused = subprocess.run(command, text=True, capture_output=True)
    assert refused.returncode != 0 and '--legacy' in refused.stderr
    assert state(old_store) == before
    plan = subprocess.run(command + ['--legacy', '--dry-run'], text=True, capture_output=True, check=True)
    assert json.loads(plan.stdout)['legacy_objects'] == ['batches']
    assert state(old_store) == before
    subprocess.run(command + ['--legacy'], capture_output=True, check=True)
    assert_baseline(old_store)


def test_failed_empty_database_upgrade_leaves_no_schema(tmp_path, monkeypatch):
    migration_directory(tmp_path, monkeypatch, {'0002_failure.sql': 'CREATE TABLE tentative(id); INVALID SQL;'})
    database = tmp_path / 'data' / 'inventory.sqlite3'
    with pytest.raises(sqlite3.OperationalError):
        migrate(database)
    assert state(database) == ([], {}, 0)


def test_cli_migrate_lists_then_applies_without_app_or_job_recovery(old_store):
    command = [sys.executable, 'manage.py', 'migrate', '--data', str(old_store.parent)]
    before = state(old_store)
    plan = subprocess.run(command + ['--dry-run'], text=True, capture_output=True, check=True)
    assert json.loads(plan.stdout)['pending'] == CURRENT_MIGRATIONS
    assert state(old_store) == before
    run = subprocess.run(command, text=True, capture_output=True, check=True)
    assert json.loads(run.stdout)['applied'] == CURRENT_MIGRATIONS
    after = state(old_store)
    assert_previous_rows(before, after)
    assert after[2] == len(CURRENT_MIGRATIONS)
    assert not (old_store.parent / 'secret.key').exists()


def test_import_preview_does_not_migrate_or_seed_locations(old_store, tmp_path):
    notes = tmp_path / 'notes'
    notes.mkdir()
    (notes / '物品.md').write_text('旧记录')
    before = state(old_store)
    assert import_from_directory(old_store.parent, notes)['new'] == 1
    assert state(old_store) == before
    missing = tmp_path / 'missing'
    assert import_from_directory(missing, notes)['new'] == 1
    assert not missing.exists()


def test_backup_manifest_and_restore_check_schema_version(old_store, tmp_path):
    migrate(old_store)
    target = backup(old_store.parent, tmp_path / 'backup.zip')
    with zipfile.ZipFile(target) as archive:
        assert json.loads(archive.read('backup.json'))['schema_version'] == len(CURRENT_MIGRATIONS)
    restored = restore(target, tmp_path / 'restored')
    assert state(restored / 'inventory.sqlite3') == state(old_store)


@pytest.mark.parametrize('version,manifest,match', [(99, 99, '版本 99'), (0, 1, '不一致')])
def test_restore_rejects_future_or_mismatched_versions(old_store, tmp_path, version, manifest, match):
    with sqlite3.connect(old_store) as conn:
        conn.execute(f'PRAGMA user_version={version}')
    archive_path = tmp_path / 'bad.zip'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        archive.write(old_store, 'inventory.sqlite3')
        archive.writestr('backup.json', json.dumps({'version': 1, 'schema_version': manifest}))
    with pytest.raises(ValueError, match=match):
        restore(archive_path, tmp_path / 'restored')


def test_restore_legacy_manifest_preserves_old_version_and_explains_upgrade(old_store, tmp_path):
    with sqlite3.connect(old_store) as conn:
        conn.execute('ALTER TABLE batches DROP COLUMN note')
    archive_path = tmp_path / 'legacy.zip'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        archive.write(old_store, 'inventory.sqlite3')
        archive.writestr('backup.json', '{"version": 1}')
    with pytest.warns(UserWarning, match='--legacy'):
        restored = restore(archive_path, tmp_path / 'restored')
    assert state(restored / 'inventory.sqlite3') == state(old_store)
    migrate(restored / 'inventory.sqlite3', legacy=True)
    assert_baseline(restored / 'inventory.sqlite3')


def test_restore_partial_legacy_backup_can_be_explicitly_upgraded(tmp_path):
    database = tmp_path / 'partial.sqlite3'
    with sqlite3.connect(database) as conn:
        conn.execute('CREATE TABLE locations(id TEXT PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, parent_id TEXT REFERENCES locations(id), created_at TEXT NOT NULL)')
    archive_path = tmp_path / 'legacy.zip'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        archive.write(database, 'inventory.sqlite3')
        archive.writestr('backup.json', '{"version": 1}')
    with pytest.warns(UserWarning, match='--legacy'):
        restored = restore(archive_path, tmp_path / 'restored')
    assert state(restored / 'inventory.sqlite3') == state(database)
    migrate(restored / 'inventory.sqlite3', legacy=True)
    assert_baseline(restored / 'inventory.sqlite3')


def test_restore_partial_backup_with_extra_objects_explains_manual_cleanup(tmp_path):
    database = tmp_path / 'inventory.sqlite3'
    with sqlite3.connect(database) as conn:
        conn.execute('CREATE TABLE extra(id)')
        conn.execute('INSERT INTO extra VALUES(7)')
    archive_path = backup(tmp_path, tmp_path / 'extra.zip')
    with pytest.warns(UserWarning, match='人工清理：表 extra') as warning:
        restored = restore(archive_path, tmp_path / 'restored')
    assert all('--legacy' not in str(entry.message) for entry in warning)
    assert state(restored / 'inventory.sqlite3') == state(database)


@pytest.mark.parametrize('sql', ['DROP INDEX candidate_merges_item', 'DROP TRIGGER new_item_showcase'])
def test_baseline_checks_indexes_and_triggers_not_just_columns(old_store, sql):
    with sqlite3.connect(old_store) as conn:
        conn.execute(sql)
    assert_rejected_unchanged(old_store.parent)
    migrate(old_store, legacy=True)
    assert_baseline(old_store)


def test_meta_reports_database_version_and_keeps_authentication(tmp_path):
    app = create_app(tmp_path, password='test', testing=True)
    client = app.test_client()
    assert client.get('/api/meta').status_code == 401
    client.post('/api/login', json={'password': 'test'}, headers={'X-Inventory-Client': 'web'})
    assert client.get('/api/meta').json['schema_version'] == len(CURRENT_MIGRATIONS)
    assert client.get('/api/meta').json['model']['name'] == 'claude-sonnet-5-5'


def test_schema_ddl_is_confined_to_migrations():
    import ast
    root = Path(__file__).resolve().parents[1]
    paths = list(root.glob('*.py')) + list((root / 'inventory').rglob('*.py'))
    for path in paths:
        if 'migrations' in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not re.search(r'\b(CREATE\s+(TABLE|INDEX|TRIGGER)|ALTER\s+TABLE)\b', node.value, re.I), path
