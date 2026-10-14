"""Single-user inventory. Run with .venv/bin/python app.py."""
import argparse
import io
import json
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import Flask, g, jsonify, request, send_file, send_from_directory, session
from categories import category_table
from inventory import db as inventory_db
from inventory.errors import BAD_REQUEST_MESSAGE, DomainError, NOT_FOUND_MESSAGE
from inventory.items import service as items_service
# Compatibility exports for existing callers; rules are owned by inventory.
from inventory.items import item_dict
from inventory.values import identifier, now, text
from inventory.operations import apply
from operation_http import context as operation_context, response as operation_response
from operation_http import json_body
from web.security import configure_access, waitress_options

from PIL import Image
import qrcode
from pillow_heif import register_heif_opener

register_heif_opener()
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
Image.MAX_IMAGE_PIXELS = 45_000_000


def transaction_item(conn, b, fields, editing=False, *, creation_reason='首次登记'):
    """Compatibility name for in-flight branches; HTTP writes validate inside apply."""
    ctx = operation_context()
    create = items_service.AgentCreateItem if ctx.actor == 'mcp' else items_service.CreateItem
    command = items_service.UpdateItem(b) if editing else create(b)
    return apply(ctx, command)


def require_location(conn, location_id):
    return items_service.require_location(conn, location_id)


def create_app(data_dir=None, password=None, testing=False, *, start_workers=False):
    app = Flask(__name__, static_folder=str(ROOT / 'static'), static_url_path='/static')
    from web.request_log import install as install_request_log
    install_request_log(app)
    configure_access(app)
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
                      SESSION_COOKIE_SAMESITE='Strict',
                      DATA_DIR=data, PASSWORD_HASH=generate_password_hash(password))
    from inventory.context import Context
    app.model_context = Context(None, data_dir=data)
    lock = threading.Lock()
    attempts = {}

    def db():
        if 'db' not in g:
            g.db = inventory_db.connect(data / 'inventory.sqlite3')
        return g.db

    app.db = db

    @app.teardown_appcontext
    def close_db(error):
        conn = g.pop('db', None)
        if conn:
            conn.close()

    inventory_db.migrate(data / 'inventory.sqlite3')
    with app.app_context():
        db().execute('PRAGMA journal_mode=WAL')

    def authenticated():
        if app.config['NO_AUTH'] or session.get('authenticated'):
            return True
        access = app.extensions['cf_access']
        return bool(access and access.authenticates(request.headers.get('Cf-Access-Jwt-Assertion')))

    @app.before_request
    def protect():
        # Reject foreign mutations, including login, unless explicitly allowed.
        if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            origin = request.headers.get('Origin')
            if origin and origin != request.host_url.rstrip('/') and origin not in app.config['ALLOWED_ORIGINS']:
                raise DomainError('forbidden', '请在应用页面内操作')
            if request.headers.get('X-Inventory-Client') != 'web':
                raise DomainError('forbidden', '缺少请求校验标记')
        if request.path.startswith(('/api/', '/photos/')) and request.path not in ('/api/login', '/api/session'):
            if not authenticated():
                raise DomainError('auth_required', '请先输入访问口令')

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Content-Security-Policy'] = "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        return response

    from web.errors import install as install_errors
    install_errors(app)

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/meta')
    def meta():
        from inventory.models.errors import MESSAGES
        return jsonify(schema_version=db().execute('PRAGMA user_version').fetchone()[0],
                       model={'name': app.model_context.model.name, 'errors': MESSAGES})

    @app.get('/api/openapi.json')
    def openapi():
        return app.response_class((ROOT / 'docs/api/openapi.json').read_bytes(), mimetype='application/json')

    @app.get('/api/session')
    def get_session():
        return jsonify(authenticated=authenticated(), no_auth=app.config['NO_AUTH'])

    @app.post('/api/login')
    def login():
        address = request.remote_addr
        with lock:
            recent = [t for t in attempts.get(address, []) if t > time.time() - 300]
            if len(recent) >= 12:
                raise DomainError('rate_limited', '尝试次数较多，请五分钟后重试')
            attempts[address] = recent + [time.time()]
        supplied = (request.get_json(silent=True) or {}).get('password', '')
        if not isinstance(supplied, str) or len(supplied) > 200 or not check_password_hash(app.config['PASSWORD_HASH'], supplied):
            raise DomainError('auth_required', '访问口令不正确')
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
        return json_body()

    from locations import install as install_locations
    install_locations(app, body, identifier, text, now)
    from consumables import install as install_consumables
    install_consumables(app, now, body)

    @app.get('/api/categories')
    def categories():
        return jsonify(category_table())

    @app.get('/api/locations')
    def locations():
        return jsonify([dict(row) for row in db().execute('''SELECT l.*, COUNT(i.id) AS count FROM locations l
                      LEFT JOIN items i ON i.location_id=l.id GROUP BY l.id ORDER BY l.created_at,l.code''')])

    @app.post('/api/locations')
    def create_location():
        from inventory.locations.service import CreateLocation
        return operation_response(apply(operation_context(), CreateLocation(body())))

    @app.patch('/api/locations/<loc_id>')
    def rename_location(loc_id):
        from inventory.locations.service import RenameLocation
        return operation_response(apply(operation_context(), RenameLocation(body(), target=loc_id)))

    @app.get('/api/locations/<loc_id>/qr')
    def location_qr(loc_id):
        if not db().execute('SELECT 1 FROM locations WHERE id=?', (loc_id,)).fetchone():
            raise DomainError('not_found', NOT_FOUND_MESSAGE)
        public = (os.environ.get('INVENTORY_PUBLIC_URL', '').strip() or request.host_url).rstrip('/')
        if urlsplit(public).scheme not in ('http', 'https'):
            raise DomainError('invalid', '访问地址配置错误')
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
        return items_service.validate_item(operation_context(), b)

    @app.post('/api/items')
    def create_item():
        b = body()
        return operation_response(transaction_item(db(), b, b))

    @app.put('/api/items/<item_id>')
    def update_item(item_id):
        b = body()
        if b.get('id') != item_id:
            raise DomainError('invalid', BAD_REQUEST_MESSAGE)
        return operation_response(transaction_item(db(), b, b, True))

    @app.get('/api/items')
    def items():
        from attributes import matches as attribute_matches
        from inventory.items.attribute_schema import ITEM_TYPE
        capability = request.args.get('capability', '').strip()
        parameter = request.args.get('parameter', '').strip()
        value = request.args.get('value', '').strip()
        category = request.args.get('category', '').strip()
        item_type = request.args.get(ITEM_TYPE, '').strip()
        if bool(parameter) != bool(value):
            raise DomainError('invalid', '参数筛选需要同时给出 parameter 和 value')
        rows = db().execute('SELECT * FROM items ORDER BY created_at DESC').fetchall()
        if not capability and not parameter and not category and not item_type:
            return jsonify([item_dict(row) for row in rows])
        documents = {}
        if capability or parameter or item_type:
            documents = {row['item_id']: json.loads(row['document'])
                         for row in db().execute('SELECT item_id, document FROM item_attributes')}
        found = []
        for row in rows:
            if category and row['category'] != category:
                continue
            if (capability or parameter or item_type) and not attribute_matches(
                    documents.get(row['id']), capability=capability, parameter=parameter, value=value,
                    item_type=item_type):
                continue
            found.append(item_dict(row))
        return jsonify(found)

    @app.get('/api/items/<item_id>/history')
    def history(item_id):
        return jsonify([dict(row) for row in db().execute('SELECT * FROM history WHERE item_id=? ORDER BY id DESC', (item_id,))])

    from inventory.jobs import Runner
    from web.errors import log_exception
    app.jobs = Runner(connection=lambda: app.db(), scope=app.app_context, folder=data / 'photos',
                      log_error=lambda message, exc: log_exception(app.logger, message, exc))

    @app.get('/api/jobs/<kind>/<job_id>')
    def job_status(kind, job_id):
        return jsonify(app.jobs.get(kind, job_id))

    from photo_processing import install as install_photos
    install_photos(app)
    from recognition import install
    install(app)
    from live_capture import install as install_live_capture
    install_live_capture(app)
    from web.client_events import install as install_client_events
    install_client_events(app)
    from batches import install as install_batches
    install_batches(app, validate_item, item_dict, now)
    from live_backfill import install as install_live_backfill
    install_live_backfill(app)
    from agent_api import install as install_agent_api
    install_agent_api(app, transaction_item, validate_item, item_dict, body, now)
    from inventory.items.service import MoveStock

    @app.get('/api/items/<item_id>')
    def item_detail(item_id):
        item = db().execute('SELECT * FROM items WHERE id=?', (identifier(item_id),)).fetchone()
        if item is None:
            raise DomainError('not_found', '物品不存在')
        return jsonify(item_dict(item))

    @app.post('/api/items/<item_id>/move')
    def move_item(item_id):
        return operation_response(apply(operation_context(), MoveStock(body(), target=identifier(item_id))))
    from showcase_processing import install as install_showcase_processing
    install_showcase_processing(app)
    from item_showcase import install as install_item_showcase
    install_item_showcase(app, body, now)
    from location_audits import install as install_location_audits
    install_location_audits(app, body, now)
    from attributes import install as install_attributes
    install_attributes(app, body, identifier, now)
    from book_lookup import install as install_book_lookup
    install_book_lookup(app, body)
    from completion import install as install_completion
    install_completion(app)
    from item_purchases import install as install_item_purchases
    install_item_purchases(app)
    from digital_holdings import install as install_digital_holdings
    install_digital_holdings(app)
    from operation_http import install_agent_routes
    install_agent_routes(app)
    app.jobs.start(enabled=app.config['START_WORKERS'], threads=not app.testing)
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
    serve(app, host=args.host, port=args.port, threads=6, **waitress_options(app))
