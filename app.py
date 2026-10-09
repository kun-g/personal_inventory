"""Single-user inventory. Run with .venv/bin/python app.py."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

from flask import Flask, abort, g, jsonify, request, send_file, send_from_directory, session
from categories import category_table
from operation_receipts import REPLAY_HEADER, replay
from quantities import quantity_value
from PIL import Image
import qrcode
from pillow_heif import register_heif_opener

register_heif_opener()
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
Image.MAX_IMAGE_PIXELS = 45_000_000


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        abort(400, '记录编号无效')


def text(value, limit=200):
    if not isinstance(value, str) or len(value) > limit:
        abort(400, '文本格式不正确或过长')
    return value.strip()


def item_dict(row):
    value = dict(row)
    value['photos'] = json.loads(value['photos'])
    value.pop('original', None)
    return value


def require_location(conn, location_id):
    if not conn.execute('SELECT 1 FROM locations WHERE id=?', (location_id,)).fetchone():
        response = jsonify(error='请选择有效的存放位置', code='location_missing')
        response.status_code = 400
        abort(response)


def transaction_item(conn, b, fields, editing=False, *, creation_reason='首次登记'):
    """Persist validated fields with the shared version, operation and history rules."""
    item_id = identifier(b.get('id'))
    op_id = identifier(b.get('operation_id'))
    payload_hash = hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        previous = replay(conn, op_id, 'edit' if editing else 'create', item_id, payload_hash,
                          conflict='该操作已经提交，请刷新查看记录')
        if previous is not None:
            return previous
        # Recheck after acquiring the write lock: the earlier field validation may race deletion.
        if 'location_id' in fields:
            require_location(conn, fields['location_id'])
        before = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if editing:
            if not before:
                abort(404)
            if b.get('version') != before['version']:
                abort(409, '记录已被修改，请重新打开后编辑')
            reason = text(b.get('reason', ''), 250)
            if not reason:
                abort(400, '请填写修改原因')
            assignments = ','.join(f'{key}=?' for key in fields)
            conn.execute(f'UPDATE items SET {assignments}, updated_at=?,version=version+1 WHERE id=?',
                         (*fields.values(), now(), item_id))
        else:
            if before:
                abort(409, '该记录已经存在，请刷新查看')
            if not json.loads(fields['photos']):
                abort(400, '请先添加一张照片')
            names = ','.join(fields)
            placeholders = ','.join('?' for _ in fields)
            conn.execute(f'INSERT INTO items(id,{names},created_at,updated_at) VALUES(?,{placeholders},?,?)',
                         (item_id, *fields.values(), now(), now()))
            reason = creation_reason
        after = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone())
        conn.execute('INSERT INTO history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
                     (item_id, json.dumps(item_dict(before)) if before else None, json.dumps(after), reason, now()))
        conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                     (op_id, 'edit' if editing else 'create', item_id, payload_hash, json.dumps(after), now()))
    return after


def create_app(data_dir=None, password=None, testing=False, *, start_workers=False):
    app = Flask(__name__, static_folder=str(ROOT / 'static'), static_url_path='/static')
    data = Path(data_dir or os.environ.get('INVENTORY_DATA', ROOT / 'data')).resolve()
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    (data / 'photos').mkdir(exist_ok=True, mode=0o700)
    secret_file = data / 'secret.key'
    if not secret_file.exists():
        secret_file.write_text(secrets.token_hex(32))
        secret_file.chmod(0o600)
    password_file = data / 'access-code.txt'
    if password is None:
        if not password_file.exists():
            password_file.write_text(secrets.token_urlsafe(12))
            password_file.chmod(0o600)
        password = password_file.read_text().strip()
    app.config.update(SECRET_KEY=secret_file.read_text(), TESTING=testing, START_WORKERS=start_workers,
                      MAX_CONTENT_LENGTH=35 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Strict', SESSION_COOKIE_SECURE=os.environ.get('INVENTORY_HTTPS') == '1',
                      DATA_DIR=data, PASSWORD_HASH=generate_password_hash(password),
                      NO_AUTH=os.environ.get('INVENTORY_NO_AUTH') == '1')
    lock = threading.Lock()
    attempts = {}

    def db():
        if 'db' not in g:
            g.db = sqlite3.connect(data / 'inventory.sqlite3', timeout=20)
            g.db.row_factory = sqlite3.Row
            g.db.execute('PRAGMA foreign_keys=ON')
        return g.db

    app.db = db

    @app.after_request
    def receipt_header(response):
        if response.status_code < 400 and g.get('operation_replayed', False):
            response.headers[REPLAY_HEADER] = 'true'
        return response

    @app.teardown_appcontext
    def close_db(error):
        conn = g.pop('db', None)
        if conn:
            conn.close()

    with app.app_context():
        db().executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS locations(
          id TEXT PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
          parent_id TEXT REFERENCES locations(id), created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS items(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, location_id TEXT NOT NULL REFERENCES locations(id),
          quantity REAL, precision TEXT NOT NULL CHECK(precision IN ('exact','estimate','unknown')),
          unit TEXT NOT NULL, category TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
          condition TEXT NOT NULL DEFAULT 'untested', identity TEXT NOT NULL DEFAULT 'pending',
          notes TEXT NOT NULL DEFAULT '', photos TEXT NOT NULL DEFAULT '[]',
          source TEXT UNIQUE, original TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          version INTEGER NOT NULL DEFAULT 1,
          CHECK(quantity IS NULL OR quantity>=0),
          CHECK((precision='unknown' AND quantity IS NULL) OR (precision!='unknown' AND quantity IS NOT NULL)));
        CREATE TABLE IF NOT EXISTS operations(
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, item_id TEXT, payload_hash TEXT NOT NULL,
          result TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history(
          id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
          before_json TEXT, after_json TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
        ''')
        db().commit()

    @app.before_request
    def protect():
        # Local app uses same-origin requests; reject cross-site mutations including login.
        if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            origin = request.headers.get('Origin')
            if origin and origin != request.host_url.rstrip('/'):
                abort(403, '请在应用页面内操作')
            if request.headers.get('X-Inventory-Client') != 'web':
                abort(403, '缺少请求校验标记')
        if request.path.startswith(('/api/', '/photos/')) and request.path not in ('/api/login', '/api/session'):
            if not app.config['NO_AUTH'] and not session.get('authenticated'):
                abort(401, '请先输入访问口令')

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Content-Security-Policy'] = "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error=error.description), error.code

    @app.errorhandler(sqlite3.IntegrityError)
    def integrity_error(error):
        return jsonify(error='记录冲突，请刷新后重试'), 409

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/session')
    def get_session():
        return jsonify(authenticated=app.config['NO_AUTH'] or bool(session.get('authenticated')), no_auth=app.config['NO_AUTH'])

    @app.post('/api/login')
    def login():
        address = request.remote_addr
        with lock:
            recent = [t for t in attempts.get(address, []) if t > time.time() - 300]
            if len(recent) >= 12:
                abort(429, '尝试次数较多，请五分钟后重试')
            attempts[address] = recent + [time.time()]
        supplied = (request.get_json(silent=True) or {}).get('password', '')
        if not isinstance(supplied, str) or len(supplied) > 200 or not check_password_hash(app.config['PASSWORD_HASH'], supplied):
            abort(401, '访问口令不正确')
        with lock:
            attempts.pop(address, None)
        session.clear()
        session['authenticated'] = True
        return jsonify(ok=True)

    @app.post('/api/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    def body():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            abort(400, '需要 JSON 对象')
        return value

    from locations import install as install_locations, SYSTEM_TYPES
    install_locations(app, body, identifier, text, now)

    @app.get('/api/categories')
    def categories():
        return jsonify(category_table())

    @app.get('/api/locations')
    def locations():
        return jsonify([dict(row) for row in db().execute('''SELECT l.*, COUNT(i.id) AS count FROM locations l
                      LEFT JOIN items i ON i.location_id=l.id GROUP BY l.id ORDER BY l.created_at,l.code''')])

    @app.post('/api/locations')
    def create_location():
        b = body()
        loc_id = identifier(b.get('id'))
        if loc_id in SYSTEM_TYPES:
            abort(400, '系统位置编号保留，不能用于新建位置')
        name = text(b.get('name', ''), 80)
        code = text(b.get('code', ''), 30).upper()
        parent = b.get('parent_id') or None
        if not name or not code:
            abort(400, '请填写位置名称和短编号')
        if parent:
            parent = identifier(parent)
        with db():
            db().execute('BEGIN IMMEDIATE')
            if parent and not db().execute('SELECT 1 FROM locations WHERE id=?', (parent,)).fetchone():
                abort(400, '上级位置不存在')
            existing = db().execute('SELECT * FROM locations WHERE id=?', (loc_id,)).fetchone()
            if existing:
                if (existing['name'], existing['code'], existing['parent_id']) != (name, code, parent):
                    abort(409, '位置编号已用于其他记录')
                return jsonify(dict(existing))
            if db().execute('SELECT 1 FROM location_history WHERE location_id=?', (loc_id,)).fetchone():
                abort(409, '该位置曾被删除，请通过变更历史恢复或使用新编号')
            db().execute('INSERT INTO locations(id,code,name,parent_id,created_at,is_system,system_type) VALUES(?,?,?,?,?,?,?)',
                         (loc_id, code, name, parent, now(), 0, None))
            created = dict(db().execute('SELECT * FROM locations WHERE id=?', (loc_id,)).fetchone())
        return jsonify(created), 201

    @app.patch('/api/locations/<loc_id>')
    def rename_location(loc_id):
        b = body()
        name = text(b.get('name', ''), 80)
        if not name:
            abort(400, '位置名称不能为空')
        app.rename_location(loc_id, name)
        return jsonify(ok=True)

    @app.get('/api/locations/<loc_id>/qr')
    def location_qr(loc_id):
        if not db().execute('SELECT 1 FROM locations WHERE id=?', (loc_id,)).fetchone():
            abort(404)
        public = os.environ.get('INVENTORY_PUBLIC_URL', request.host_url).rstrip('/')
        if urlsplit(public).scheme not in ('http', 'https'):
            abort(400, '访问地址配置错误')
        output = io.BytesIO()
        qrcode.make(public + '/?location=' + loc_id).save(output, format='PNG')
        output.seek(0)
        return send_file(output, mimetype='image/png')

    @app.get('/photos/<name>')
    def photo(name):
        requested = name
        name = app.resolve_showcase_variant(name)
        if not (data / 'photos' / name).is_file():
            response = app.photo_placeholder(name)
        else:
            response = send_from_directory(data / 'photos', name)
        if requested != name:
            response.headers['Cache-Control'] = 'no-store'
        return response

    def validate_item(b):
        precision = b.get('precision', 'unknown')
        if precision not in ('exact', 'estimate', 'unknown'):
            abort(400, '数量精度无效')
        quantity = None
        if precision != 'unknown':
            try:
                quantity = quantity_value(b['quantity'])
            except (ValueError, TypeError, KeyError):
                abort(400, '请填写有效的非负数量')
        location = identifier(b.get('location_id'))
        require_location(db(), location)
        photos = b.get('photos', [])
        if not isinstance(photos, list) or len(photos) > 8:
            abort(400, '每条记录最多 8 张照片')
        for photo_id in photos:
            if not isinstance(photo_id, str) or len(photo_id) != 76 or not photo_id.endswith('.preview.jpg') or any(c not in '0123456789abcdef' for c in photo_id[:64]) or not app.photo_exists(photo_id):
                abort(400, '照片尚未上传完成')
            app.require_user_photo(photo_id)
        condition = b.get('condition', 'untested')
        identity = b.get('identity', 'pending')
        if condition not in ('untested', 'usable', 'broken', 'disposed', 'incoming') or identity not in ('pending', 'confirmed'):
            abort(400, '物品状态无效')
        unit = text(b.get('unit', '件'), 20)
        if not unit:
            abort(400, '请填写单位')
        return dict(name=text(b.get('name', ''), 150) or '待识别物品', location_id=location,
                    quantity=quantity, precision=precision, unit=unit,
                    category=text(b.get('category', ''), 80), model=text(b.get('model', ''), 150),
                    condition=condition, identity=identity, notes=text(b.get('notes', ''), 5000),
                    photos=json.dumps(photos))

    @app.post('/api/items')
    def create_item():
        b = body()
        item = transaction_item(db(), b, validate_item(b))
        if item['identity'] == 'pending':
            app.enqueue_recognition(item['id'])
        return jsonify(item), 201

    @app.put('/api/items/<item_id>')
    def update_item(item_id):
        b = body()
        if b.get('id') != item_id:
            abort(400)
        return jsonify(transaction_item(db(), b, validate_item(b), True))

    @app.get('/api/items')
    def items():
        from attributes import matches as attribute_matches
        capability = request.args.get('capability', '').strip()
        parameter = request.args.get('parameter', '').strip()
        value = request.args.get('value', '').strip()
        category = request.args.get('category', '').strip()
        if bool(parameter) != bool(value):
            abort(400, '参数筛选需要同时给出 parameter 和 value')
        rows = db().execute('SELECT * FROM items ORDER BY created_at DESC').fetchall()
        if not capability and not parameter and not category:
            return jsonify([item_dict(row) for row in rows])
        documents = {}
        if capability or parameter:
            documents = {row['item_id']: json.loads(row['document'])
                         for row in db().execute('SELECT item_id, document FROM item_attributes')}
        found = []
        for row in rows:
            if category and row['category'] != category:
                continue
            if (capability or parameter) and not attribute_matches(
                    documents.get(row['id']), capability=capability, parameter=parameter, value=value):
                continue
            found.append(item_dict(row))
        return jsonify(found)

    @app.get('/api/items/<item_id>/history')
    def history(item_id):
        return jsonify([dict(row) for row in db().execute('SELECT * FROM history WHERE item_id=? ORDER BY id DESC', (item_id,))])

    from photo_processing import install as install_photos
    install_photos(app)
    from recognition import install
    install(app)
    from batches import install as install_batches
    install_batches(app, validate_item, item_dict, now)
    from agent_api import install as install_agent_api
    install_agent_api(app, transaction_item, validate_item, item_dict, body, now)
    from showcase_processing import install as install_showcase_processing
    install_showcase_processing(app)
    from item_showcase import install as install_item_showcase
    install_item_showcase(app, body, now)
    from attributes import install as install_attributes
    install_attributes(app, body, identifier, now)
    return app


if __name__ == '__main__':
    from waitress import serve
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--reload', action='store_true', help='代码变化后自动重启（开发模式）')
    args = parser.parse_args()
    if args.reload:
        import sys
        from dev_reload import supervise
        supervise([sys.executable, str(Path(__file__).resolve()), '--host', args.host, '--port', str(args.port)], Path(__file__).resolve().parent)
        raise SystemExit(0)
    app = create_app(start_workers=True)
    print(f'Inventory: http://{args.host}:{args.port}', flush=True)
    print(f'访问口令文件: {app.config["DATA_DIR"] / "access-code.txt"}', flush=True)
    serve(app, host=args.host, port=args.port, threads=6)
