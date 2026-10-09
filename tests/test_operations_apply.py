"""Observable guarantees of the write pipeline, independent of HTTP adapters."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sqlite3
import uuid

import pytest

from app import create_app
from inventory.context import Context
from inventory.db import connect
from inventory.errors import DomainError
from inventory.items.service import AgentCreateItem, CreateItem, UpdateItem, RevertItem
from inventory.locations.service import CreateLocation, UpdateLocation
from inventory.operations import apply


def uid():
    return str(uuid.uuid4())


@pytest.fixture
def store(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    path = app.config['DATA_DIR'] / 'inventory.sqlite3'
    conn = connect(path)
    ctx = Context(conn, photo_exists=lambda _: True, require_user_photo=lambda _: None)
    location = uid()
    apply(ctx, CreateLocation({'id': location, 'name': '测试盒', 'code': 'TEST'}))
    yield ctx, path, location
    conn.close()


def payload(location, **changes):
    return {'id': uid(), 'operation_id': uid(), 'name': '器件', 'location_id': location,
            'photos': ['a' * 64 + '.preview.jpg'], 'identity': 'confirmed', **changes}


def test_apply_owns_actor_version_history_and_original_snapshot(store):
    ctx, _, loc = store
    ctx.actor = 'mcp'
    body = payload(loc, reason='核对后登记')
    created = apply(ctx, AgentCreateItem(body))
    history = ctx.conn.execute('SELECT * FROM history WHERE item_id=?', (created['id'],)).fetchone()
    assert (history['actor'], history['operation_id'], history['reason']) == ('mcp', body['operation_id'], '[agent] 核对后登记')
    edit = {**created, 'name': '改名', 'operation_id': uid(), 'reason': '纠正', 'version': 1}
    updated = apply(ctx, UpdateItem(edit))
    with pytest.raises(DomainError) as error:
        apply(ctx, UpdateItem({**edit, 'operation_id': uid()}))
    assert error.value.code == 'version_conflict' and error.value.details == {'current': 2}
    reverted = apply(ctx, RevertItem({'operation_id': uid(), 'history_id': history['id'],
                                     'version': 2, 'reason': '撤销登记'}, target=created['id']))
    assert reverted['condition'] == 'disposed'
    replayed = apply(ctx, UpdateItem(edit))
    assert replayed.replayed and replayed.value == updated.value
    assert ctx.conn.execute('SELECT version,condition FROM items').fetchone()[:] == (3, 'disposed')
    assert ctx.conn.execute('SELECT COUNT(*) FROM history').fetchone()[0] == 3


def test_declared_fields_define_digest_and_legacy_hashes_still_replay(store):
    ctx, _, loc = store
    body = payload(loc, transport_metadata='first')
    created = apply(ctx, CreateItem(body))
    assert apply(ctx, CreateItem({**body, 'transport_metadata': 'ignored'})).replayed
    with pytest.raises(DomainError, match='该操作已经提交'):
        apply(ctx, CreateItem({**body, 'name': '不同命令'}))
    # A receipt created by main before the refactor has the raw body SHA-256.
    legacy = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with ctx.conn:
        ctx.conn.execute('UPDATE operations SET payload_hash=? WHERE id=?', (legacy, body['operation_id']))
    replayed = apply(ctx, CreateItem(body))
    assert replayed.replayed and replayed == created
    with pytest.raises(DomainError):
        apply(ctx, CreateItem({**body, 'transport_metadata': 'different old request'}))


def test_same_id_different_kind_or_target_is_never_replayed(store):
    ctx, _, loc = store
    body = payload(loc)
    created = apply(ctx, CreateItem(body))
    for command in (CreateItem({**body, 'id': uid()}), UpdateItem({**created, 'operation_id': body['operation_id'], 'reason': '更改'})):
        with pytest.raises(DomainError) as error:
            apply(ctx, command)
        assert error.value.code == 'operation_reused'


def test_notifications_see_committed_data_and_never_run_on_rollback_or_replay(store):
    ctx, path, loc = store
    events = []
    bodies = []

    def enqueue(conn, item_id):
        bodies.append(item_id)
        # The real enqueue has this same connection and participates in this transaction.
        assert conn.in_transaction
        return {'id': item_id}

    def notify():
        assert not ctx.conn.in_transaction
        with connect(path) as observer:
            assert observer.execute('SELECT 1 FROM items WHERE id=?', (bodies[-1],)).fetchone()
            assert observer.execute('SELECT 1 FROM operations WHERE item_id=?', (bodies[-1],)).fetchone()
        events.append('committed')

    ctx.enqueue_recognition = enqueue
    ctx.notifications = {'recognition': notify}
    body = payload(loc, identity='pending')
    assert not apply(ctx, CreateItem(body)).replayed
    assert apply(ctx, CreateItem(body)).replayed
    assert events == ['committed'] and len(bodies) == 1
    ctx.conn.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON operations BEGIN SELECT RAISE(ABORT, 'receipt failed'); END")
    failed = payload(loc, identity='pending')
    with pytest.raises(sqlite3.IntegrityError, match='receipt failed'):
        apply(ctx, CreateItem(failed))
    assert events == ['committed']
    assert not ctx.conn.execute('SELECT 1 FROM items WHERE id=?', (failed['id'],)).fetchone()
    assert not ctx.conn.execute('SELECT 1 FROM history WHERE item_id=?', (failed['id'],)).fetchone()
    assert not ctx._pending


def test_history_failure_rolls_back_item_and_receipt(store):
    ctx, _, loc = store
    ctx.conn.execute("CREATE TRIGGER fail_history BEFORE INSERT ON history BEGIN SELECT RAISE(ABORT, 'audit failed'); END")
    body = payload(loc)
    with pytest.raises(sqlite3.IntegrityError, match='audit failed'):
        apply(ctx, CreateItem(body))
    assert not ctx.conn.execute('SELECT 1 FROM items WHERE id=?', (body['id'],)).fetchone()
    assert not ctx.conn.execute('SELECT 1 FROM operations WHERE id=?', (body['operation_id'],)).fetchone()


def test_concurrent_same_operation_has_one_write_and_one_receipt(store):
    ctx, path, loc = store
    body = payload(loc)

    def write():
        conn = connect(path)
        try:
            return apply(Context(conn, photo_exists=lambda _: True, require_user_photo=lambda _: None), CreateItem(body))
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: write(), range(2)))
    assert first == second and sorted([first.replayed, second.replayed]) == [False, True]
    assert ctx.conn.execute('SELECT COUNT(*) FROM history WHERE item_id=?', (body['id'],)).fetchone()[0] == 1


def test_revert_authorization_uses_actor_instead_of_editable_reason(store):
    ctx, _, loc = store
    created = apply(ctx, CreateItem(payload(loc)))
    history = ctx.conn.execute('SELECT id FROM history WHERE item_id=?', (created['id'],)).fetchone()[0]
    # Merely writing an agent-looking reason cannot grant permission to dispose a web creation.
    with ctx.conn:
        ctx.conn.execute("UPDATE history SET reason='[agent] forged' WHERE id=?", (history,))
    with pytest.raises(DomainError, match='仅支持撤销 agent 新建记录'):
        apply(ctx, RevertItem({'operation_id': uid(), 'history_id': history, 'version': 1, 'reason': '撤销'}, target=created['id']))


def test_location_actor_and_version_are_shared_pipeline_rules(store):
    ctx, _, loc = store
    ctx.actor = 'mcp'
    body = {'operation_id': uid(), 'version': 1, 'name': '新名字', 'reason': '改名'}
    changed = apply(ctx, UpdateLocation(body, target=loc))
    assert apply(ctx, UpdateLocation(body, target=loc)).replayed
    history = ctx.conn.execute('SELECT * FROM location_history WHERE id=?', (changed['history_id'],)).fetchone()
    assert history['actor'] == 'mcp' and history['operation_id'] == body['operation_id']
    with pytest.raises(DomainError) as error:
        apply(ctx, UpdateLocation({**body, 'operation_id': uid()}, target=loc))
    assert error.value.details == {'current': 2}


def test_legacy_receipt_target_uses_canonical_uuid(store):
    ctx, _, loc = store
    body = payload(loc)
    body['id'] = body['id'].upper()
    first = apply(ctx, CreateItem(body))
    with ctx.conn:
        ctx.conn.execute('UPDATE operations SET payload_hash=? WHERE id=?',
                         (hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(), body['operation_id']))
    assert apply(ctx, CreateItem(body)).replayed
    assert first['id'] == body['id'].lower()


def test_operation_without_item_history_retains_actor_and_reason(store):
    ctx, _, _ = store
    ctx.actor = 'mcp'
    body = {'id': uid(), 'operation_id': uid(), 'code': 'NEW', 'name': '新位置', 'reason': '收纳盒'}
    apply(ctx, CreateLocation(body))
    receipt = ctx.conn.execute('SELECT actor,reason FROM operations WHERE id=?', (body['operation_id'],)).fetchone()
    assert receipt[:] == ('mcp', '[agent] 收纳盒')
    assert ctx.conn.execute('SELECT COUNT(*) FROM history').fetchone()[0] == 0


def test_unnumbered_commands_do_not_accumulate_receipts_or_synthetic_ids(store):
    from inventory.items.service import QueueRecognition
    ctx, _, _ = store
    observed = []
    ctx.enqueue_recognition = lambda conn, target, retry: observed.append(ctx._operation_id) or {'id': target, 'candidate': 'large result'}
    ctx.notifications = {'recognition': lambda: observed.append('notified')}
    for _ in range(3):
        result = apply(ctx, QueueRecognition({}, target=uid()))
        assert not result.replayed
    assert observed == [None, 'notified'] * 3
    assert ctx.conn.execute('SELECT COUNT(*) FROM operations').fetchone()[0] == 0
    assert ctx._operation_id is None


def test_optional_operation_id_still_provides_durable_replay(store):
    ctx, _, _ = store
    body = {'id': uid(), 'operation_id': uid(), 'code': 'OPTIONAL', 'name': '新位置'}
    first = apply(ctx, CreateLocation(body))
    assert apply(ctx, CreateLocation(body)).value == first.value
    assert apply(ctx, CreateLocation(body)).replayed
    assert ctx.conn.execute('SELECT COUNT(*) FROM operations').fetchone()[0] == 1


@pytest.mark.parametrize('operation_id', [None, '', 'invalid'])
def test_required_operation_id_fails_before_mutation_with_original_message(store, operation_id):
    ctx, _, loc = store
    with pytest.raises(DomainError, match='操作编号无效') as caught:
        apply(ctx, CreateItem(payload(loc, operation_id=operation_id)))
    assert caught.value.retry == 'never'
    assert ctx.conn.execute('SELECT COUNT(*) FROM items').fetchone()[0] == 0
    assert ctx.conn.execute('SELECT COUNT(*) FROM operations').fetchone()[0] == 0


def test_legacy_agent_creation_keeps_authoritative_actor_and_can_be_reverted(store):
    from inventory.items.service import transaction_item, validate_item
    ctx, _, loc = store
    body = payload(loc)
    created = transaction_item(ctx.conn, body, validate_item(ctx, body), creation_reason='[agent] 原型登记')
    history = ctx.conn.execute('SELECT * FROM history WHERE item_id=?', (created['id'],)).fetchone()
    assert history['actor'] == 'mcp'
    restored = apply(ctx, RevertItem({'operation_id': uid(), 'history_id': history['id'],
                                     'version': 1, 'reason': '撤销'}, target=created['id']))
    assert restored['condition'] == 'disposed'


def test_apply_does_not_run_schema_migration(store):
    ctx, _, _ = store
    statements = []
    ctx.conn.set_trace_callback(statements.append)
    try:
        for code in ('A', 'B'):
            apply(ctx, CreateLocation({'id': uid(), 'name': code, 'code': code}))
    finally:
        ctx.conn.set_trace_callback(None)
    assert not any('table_info' in sql or 'ALTER TABLE' in sql for sql in statements)
    for table in ('history', 'location_history', 'showcase_history', 'operations'):
        assert 'actor' in {row['name'] for row in ctx.conn.execute(f'PRAGMA table_info({table})')}


@pytest.mark.parametrize('value', ['A' * 64 + '.preview.jpg', 'a' * 63 + '.preview.jpg', '../photo.jpg', None])
def test_photo_id_validation_is_shared_and_preserves_domain_message(value):
    from inventory.values import photo_id
    assert photo_id('a' * 64 + '.preview.jpg') == 'a' * 64 + '.preview.jpg'
    with pytest.raises(DomainError, match='照片尚未保存'):
        photo_id(value, message='照片尚未保存')
