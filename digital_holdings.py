"""HTTP and CLI adapters for digital holdings. Rules live in inventory.digital.service."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import uuid

from flask import jsonify, request

from inventory.context import Context
from inventory.db import connect, migrate
from inventory.digital.service import (
    ChangeStatus, CreateHolding, ImportInbox, RecordCharge, UpdateHolding, as_of_date, get_holding,
    list_holdings, load_config, preview_import, risks, similar, summary, upcoming, window,
)
from inventory.operations import apply
from inventory.values import identifier
from operation_http import actor, context, json_body, response

MAX_INBOX_BYTES = 10_000_000


def install(app):
    def reveal():
        # Numbers stay masked for MCP even if a caller asks; the browser may reveal them.
        return (actor() == 'web'
                and request.args.get('reveal', '').strip().lower() in {'1', 'true', 'yes'})

    def as_of():
        return as_of_date(request.args.get('as_of', ''))

    def config():
        return load_config(app.config['DATA_DIR'])

    @app.get('/api/digital/holdings')
    def digital_holdings():
        args = request.args
        return jsonify(holdings=list_holdings(app.db(), as_of=as_of(), reveal=reveal(), kind=args.get('kind', ''),
                                              group=args.get('group', ''), status=args.get('status', '')))

    @app.post('/api/digital/holdings')
    def create_digital_holding():
        return response(apply(context(), CreateHolding(json_body())))

    @app.get('/api/digital/holdings/<holding_id>')
    def digital_holding(holding_id):
        return jsonify(get_holding(app.db(), identifier(holding_id), as_of=as_of(), reveal=reveal()))

    @app.put('/api/digital/holdings/<holding_id>')
    def update_digital_holding(holding_id):
        return response(apply(context(), UpdateHolding(json_body(), target=identifier(holding_id))))

    @app.post('/api/digital/holdings/<holding_id>/status')
    def change_digital_status(holding_id):
        return response(apply(context(), ChangeStatus(json_body(), target=identifier(holding_id))))

    @app.post('/api/digital/holdings/<holding_id>/charges')
    def record_digital_charge(holding_id):
        return response(apply(context(), RecordCharge(json_body(), target=identifier(holding_id))))

    @app.get('/api/digital/summary')
    def digital_summary():
        return jsonify(summary(app.db(), config(), as_of=as_of()))

    @app.get('/api/digital/upcoming')
    def digital_upcoming():
        settings = config()
        days = window(request.args.get('days'), settings['window_days'], 'days')
        return jsonify(upcoming(app.db(), settings, as_of=as_of(), days=days))

    @app.get('/api/digital/risks')
    def digital_risks():
        settings = config()
        days = window(request.args.get('days'), settings['window_days'], 'days')
        topup = window(request.args.get('topup_days'), settings['phone_topup_days'], 'topup_days', 3650)
        return jsonify(risks(app.db(), settings, as_of=as_of(), days=days, topup_days=topup))

    @app.get('/api/digital/similar')
    def digital_similar():
        args = request.args
        return jsonify(similar(app.db(), as_of=as_of(), name=args.get('name', ''), group=args.get('group', ''),
                               keyword=args.get('keyword', '')))


def import_inbox(data, source, *, commit=False, operation_id=None):
    """Preview by default. The default operation_id comes from the file bytes, so a rerun replays."""
    path = Path(source)
    if path.stat().st_size > MAX_INBOX_BYTES:
        raise ValueError('收件箱文件超过 10 MB')
    raw = path.read_bytes()
    inbox = json.loads(raw.decode('utf-8'))
    operation_id = operation_id or str(uuid.uuid5(uuid.NAMESPACE_URL, 'digital-inbox:' + hashlib.sha256(raw).hexdigest()))
    data = Path(data).resolve()
    database = data / 'inventory.sqlite3'
    if commit:
        preview_import(None, inbox)  # Reject a malformed envelope before creating or migrating storage.
        migrate(database)
        with closing(connect(database)) as conn:
            result = apply(Context(conn, actor='cli', data_dir=data),
                           ImportInbox({'inbox': inbox, 'operation_id': operation_id}))
            return dict(result.value, operation_id=operation_id, replayed=result.replayed)
    if not database.exists():
        return dict(preview_import(None, inbox), operation_id=operation_id, migration_required=True)
    with closing(connect(database, readonly=True)) as conn:
        stored = conn.execute("SELECT 1 FROM sqlite_master WHERE name='digital_holdings'").fetchone() is not None
        return dict(preview_import(conn, inbox, stored=stored), operation_id=operation_id,
                    migration_required=not stored)


def configure(sub):
    imp = sub.add_parser('digital-import', help='预览或导入数字家当收件箱（JSON）；默认只预览')
    imp.add_argument('source', help='format=digital-holdings-inbox 的 JSON 文件，见 docs/features/digital-holdings.md')
    imp.add_argument('--data', required=True, help='显式指定数据目录')
    imp.add_argument('--apply', action='store_true', help='执行导入；不加只预览，不写库')
    imp.add_argument('--operation-id', help='UUID；默认由文件内容生成，同一文件重跑返回首次回执')


def run(args):
    return import_inbox(args.data, args.source, commit=args.apply, operation_id=args.operation_id)
