"""Service-layer tests for the inventory kernel: no HTTP client, no Flask request."""
import json
import uuid

import pytest

from app import create_app
from inventory import operations
from inventory.db import connect, immediate
from inventory.errors import ERRORS, DomainError
from inventory.items import transaction_item
from inventory.values import identifier, now, text


def uid():
    return str(uuid.uuid4())


@pytest.fixture
def conn(tmp_path):
    app = create_app(tmp_path / 'data', password='test-password', testing=True)
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    conn.execute('INSERT INTO locations(id,code,name,parent_id,created_at) VALUES(?,?,?,?,?)', ('loc', 'A01', '元件盒', None, now()))
    conn.commit()
    yield conn
    conn.close()


def fields(**values):
    return dict(dict(name='电阻', location_id='loc', quantity=3.0, precision='exact', unit='个',
                     photos=json.dumps(['p.preview.jpg'])), **values)


def create(conn, **payload):
    payload = dict(id=uid(), operation_id=uid(), **payload)
    return payload, transaction_item(conn, payload, fields())


def test_every_error_code_has_status_and_retry_hint():
    for code, (status, retry) in ERRORS.items():
        assert 400 <= status < 600 and retry in ('never', 'refresh', 'wait', 'same'), code
    with pytest.raises(ValueError):
        DomainError('made_up', 'x')
    error = DomainError('version_conflict', '记录已被修改', details={'current': 2})
    assert (error.status, error.retry) == (409, 'refresh')
    assert error.to_dict() == {'error': '记录已被修改', 'code': 'version_conflict',
                               'retry': 'refresh', 'details': {'current': 2}}


def test_value_helpers_raise_invalid():
    assert identifier(uuid.UUID(int=1)) == '00000000-0000-0000-0000-000000000001'
    assert text('  名称 ') == '名称'
    for call in (lambda: identifier('x'), lambda: text(3), lambda: text('a' * 201)):
        with pytest.raises(DomainError) as caught:
            call()
        assert caught.value.code == 'invalid'


def test_create_replays_receipt_and_reports_it(conn):
    payload, item = create(conn)
    seen = []
    assert transaction_item(conn, payload, fields(name='另一个'), on_replay=lambda: seen.append(1)) == item
    assert seen == [1]
    assert conn.execute('SELECT COUNT(*) FROM items').fetchone()[0] == 1
    history = conn.execute('SELECT before_json, reason FROM history').fetchall()
    assert [(row['before_json'], row['reason']) for row in history] == [(None, '首次登记')]


def test_reused_operation_id_is_a_structured_conflict(conn):
    payload, _ = create(conn)
    with pytest.raises(DomainError) as caught:
        transaction_item(conn, {**payload, 'notes': 'changed'}, fields())
    assert (caught.value.code, caught.value.retry) == ('operation_reused', 'never')


def test_edit_version_conflict_carries_current_version(conn):
    _, item = create(conn)
    edit = dict(id=item['id'], operation_id=uid(), version=item['version'] + 1, reason='改数量')
    with pytest.raises(DomainError) as caught:
        transaction_item(conn, edit, {'quantity': 4.0}, editing=True)
    assert caught.value.code == 'version_conflict'
    assert caught.value.details == {'current': item['version']}
    # A failed write leaves no receipt and no history behind.
    assert conn.execute('SELECT COUNT(*) FROM operations').fetchone()[0] == 1
    assert conn.execute('SELECT COUNT(*) FROM history').fetchone()[0] == 1


def test_create_rejects_taken_id_and_missing_photo(conn):
    payload, _ = create(conn)
    with pytest.raises(DomainError) as caught:
        transaction_item(conn, {**payload, 'operation_id': uid()}, fields())
    assert caught.value.code == 'id_taken'
    with pytest.raises(DomainError) as caught:
        transaction_item(conn, dict(id=uid(), operation_id=uid()), fields(photos='[]'))
    assert (caught.value.code, caught.value.details) == ('invalid', {'field': 'photos'})


def test_immediate_rolls_back_on_error(conn):
    from inventory.context import Context
    from inventory.locations.service import CreateLocation
    conn.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON operations BEGIN SELECT RAISE(ABORT, 'boom'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError, match='boom'):
        operations.apply(Context(conn), CreateLocation({'id': uid(), 'operation_id': uid(), 'name': '回滚', 'code': 'ROLLBACK'}))
    assert conn.execute("SELECT COUNT(*) FROM locations WHERE code='ROLLBACK'").fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM operations').fetchone()[0] == 0


def test_http_error_keeps_message_and_adds_code(tmp_path):
    app = create_app(tmp_path / 'data', password='test-password', testing=True)
    client = app.test_client()
    headers = {'X-Inventory-Client': 'web'}
    client.post('/api/login', json={'password': 'test-password'}, headers=headers)
    response = client.post('/api/locations', json={'id': 'not-a-uuid', 'name': 'x', 'code': 'X'}, headers=headers)
    assert response.status_code == 400
    assert response.json == {'error': '记录编号无效', 'code': 'invalid', 'retry': 'never', 'details': {}}
