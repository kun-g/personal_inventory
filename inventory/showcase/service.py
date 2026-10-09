"""Showcase candidates and selection under the common write pipeline."""
import json
from urllib.parse import urlsplit

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.migrations.audit import migrate
from inventory.errors import DomainError
from inventory.values import identifier, text, now, photo_id


def web_url(value):
    value = text(value, 2000)
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or any(ord(c) <= 32 for c in value)):
            raise ValueError()
        parsed.port
    except ValueError:
        raise DomainError('invalid', '来源必须是有效的 HTTPS URL，不能包含登录信息')
    return value


def initialize(conn):
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS showcase_candidates(
        id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
        kind TEXT NOT NULL CHECK(kind IN ('reference','generated')), photo_id TEXT NOT NULL,
        source_url TEXT, image_url TEXT, source TEXT NOT NULL, note TEXT NOT NULL,
        created_at TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS showcase_candidate_item ON showcase_candidates(item_id);
    CREATE INDEX IF NOT EXISTS showcase_candidate_photo ON showcase_candidates(photo_id);
    CREATE TABLE IF NOT EXISTS item_showcases(
        item_id TEXT PRIMARY KEY REFERENCES items(id),
        kind TEXT NOT NULL DEFAULT 'cutout' CHECK(kind IN ('cutout','reference','generated','original')),
        photo_id TEXT, candidate_id TEXT REFERENCES showcase_candidates(id),
        version INTEGER NOT NULL DEFAULT 1, confirmed_by_user INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS showcase_history(
        id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
        before_json TEXT NOT NULL, after_json TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
    INSERT OR IGNORE INTO item_showcases(item_id,updated_at) SELECT id,created_at FROM items;
    CREATE TRIGGER IF NOT EXISTS new_item_showcase AFTER INSERT ON items BEGIN
        INSERT INTO item_showcases(item_id,updated_at) VALUES(new.id,new.created_at);
    END;
    ''')
    migrate(conn, tables=('showcase_history',), receipts=False)
    conn.commit()

def item(ctx, item_id):
    row = ctx.conn.execute('SELECT * FROM items WHERE id=?', (identifier(item_id),)).fetchone()
    if row is None:
        raise DomainError('not_found', '物品不存在')
    return {**dict(row), 'photos': json.loads(row['photos'])}

def valid_photo(ctx, value):
    photo_id(value, message='照片编号无效或尚未上传完成')
    if not ctx.photo_exists(value):
        raise DomainError('invalid', '照片编号无效或尚未上传完成')
    return value

class AddCandidate(Command):
    uuid_target = True
    fields = frozenset(('kind', 'photo_id', 'official_source', 'source_url', 'image_url', 'source', 'generation_requested_by_user', 'note', 'reason'))
    kind = 'showcase_candidate'
    replay_status = 201

    def _execute(self, ctx):
        conn, payload = ctx.conn, self.payload
        record = item(ctx, self.target)
        operation_id = ctx._operation_id
        operations._reason(ctx, payload.get('reason'), message='请填写原因')
        kind = payload.get('kind')
        if kind not in ('reference', 'generated'):
            raise DomainError('invalid', '候选类型必须为 reference 或 generated')
        photo_id = valid_photo(ctx, payload.get('photo_id'))
        if ctx.photo_origin(photo_id) != kind:
            raise DomainError('invalid', '候选来源不符；实拍不能作为候选，请通过专用入口上传对应的参考图或 AI 生成图')
        if kind == 'reference':
            if payload.get('official_source') is not True:
                raise DomainError('invalid', '请先核对参考图来自官方，并声明 official_source=true')
            source_url, image_url = web_url(payload.get('source_url')), web_url(payload.get('image_url'))
            source = text(payload.get('source'), 250)
            if not source:
                raise DomainError('invalid', '请填写官方来源名称')
        else:
            if payload.get('generation_requested_by_user') is not True:
                raise DomainError('invalid', '仅在用户明确要求生成时提交生成图候选')
            source_url, image_url, source = None, None, 'AI 生成'
        note = text(payload.get('note', ''), 2000)
        conn.execute('INSERT INTO showcase_candidates VALUES(?,?,?,?,?,?,?,?,?)',
                     (operation_id, record['id'], kind, photo_id, source_url, image_url, source, note, now()))
        return operations.Result(ctx.showcase_candidate_view(conn.execute('SELECT * FROM showcase_candidates WHERE id=?', (operation_id,)).fetchone()), status=201)


class SelectShowcase(Command):
    uuid_target = True
    fields = frozenset(('version', 'confirmed_by_user', 'kind', 'candidate_id', 'photo_id', 'reason'))
    kind = 'showcase_select'
    replay_status = 200

    def _execute(self, ctx):
        conn, payload = ctx.conn, self.payload
        record = item(ctx, self.target)
        reason = operations._reason(ctx, payload.get('reason'), message='请填写原因')
        if payload.get('confirmed_by_user') is not True:
            raise DomainError('invalid', '展示图选择必须先由用户明确确认')
        before = dict(conn.execute('SELECT * FROM item_showcases WHERE item_id=?', (record['id'],)).fetchone())
        operations._expect_version(before['version'], payload.get('version'), '展示图选择已改变，请重新查看候选后确认', strict=True)
        kind = payload.get('kind')
        candidate_id, photo_id = None, None
        if kind in ('reference', 'generated'):
            candidate_id = identifier(payload.get('candidate_id'))
            row = conn.execute('SELECT * FROM showcase_candidates WHERE id=? AND item_id=? AND kind=?',
                               (candidate_id, record['id'], kind)).fetchone()
            if not row:
                raise DomainError('invalid', '候选不属于这个物品或类型不符')
            if ctx.photo_state(row['photo_id']) != 'ready':
                raise DomainError('not_ready', '候选图片尚未就绪，请等待预览或重试预览')
        elif kind in ('cutout', 'original'):
            photo_id = valid_photo(ctx, payload.get('photo_id'))
            if photo_id not in record['photos']:
                raise DomainError('invalid', '请选择该物品的实拍照片')
        else:
            raise DomainError('invalid', '展示图类型无效')
        conn.execute('''UPDATE item_showcases SET kind=?,photo_id=?,candidate_id=?,version=version+1,
                        confirmed_by_user=1,updated_at=? WHERE item_id=?''',
                     (kind, photo_id, candidate_id, now(), record['id']))
        after = dict(conn.execute('SELECT * FROM item_showcases WHERE item_id=?', (record['id'],)).fetchone())
        operations._record_history(ctx, record['id'], before, after, reason, table='showcase_history')
        return ctx.showcase_view(record)


class RetryShowcase(Command):
    uuid_target = True
    fields = frozenset(('photo_id', 'reason'))
    kind = 'showcase_retry'
    replay_status = 202

    def _execute(self, ctx):
        conn, payload = ctx.conn, self.payload
        record = item(ctx, self.target)
        operations._reason(ctx, payload.get('reason'), message='请填写原因')
        photo_id = valid_photo(ctx, payload.get('photo_id'))
        if photo_id not in record['photos']:
            raise DomainError('invalid', '只能重新抠图该物品的实拍照片')
        conn.execute('''INSERT INTO showcase_jobs(photo_id,status,background) VALUES(?,'queued',?)
            ON CONFLICT(photo_id) DO UPDATE SET status='queued',error=NULL,result='{}'
            WHERE showcase_jobs.status NOT IN ('queued','running')''', (photo_id, ctx.showcase_background(record['category'])))
        row = dict(conn.execute('SELECT * FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone())
        row['result'] = json.loads(row['result'])
        ctx._notify('showcase')
        return operations.Result(row, status=202)
