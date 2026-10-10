"""Recognition enqueue semantics; the caller owns transaction and notification."""
import json
import uuid
from inventory.errors import DomainError
from inventory.values import now
from inventory.jobs import job_ref


def enqueue_in_transaction(conn, item_id, retry=False, *, model):
    item = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
    if not item:
        raise DomainError('not_found', '物品不存在')
    if not json.loads(item['photos']):
        raise DomainError('invalid', '请先添加物品照片')
    existing = conn.execute("SELECT * FROM recognition_jobs WHERE item_id=? AND version=? AND status IN ('queued','running','ready') ORDER BY rowid DESC LIMIT 1", (item_id, item['version'])).fetchone()
    if existing and (not retry or existing['status'] in ('queued', 'running')):
        job = dict(existing)
    else:
        job = dict(id=str(uuid.uuid4()), item_id=item_id, version=item['version'], photos=item['photos'],
                   status='queued', candidate=None, error=None, model=model, created_at=now(), updated_at=now())
        conn.execute('INSERT INTO recognition_jobs VALUES(:id,:item_id,:version,:photos,:status,:candidate,:error,:model,:created_at,:updated_at)', job)
    return {**job, 'job': job_ref('recognition', job)}
