"""ADR-0008 boundaries, including negative examples for each forbidden bypass."""
import ast
from pathlib import Path
import re

import pytest

from inventory import operations

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = {'items', 'locations', 'batches', 'showcase', 'audits', 'live', 'purchases', 'digital'}
OWNERS = {
    'purchase_orders': 'inventory/purchases/', 'purchase_lines': 'inventory/purchases/',
    'purchase_reference_history': 'inventory/purchases/',
    'item_purchases': 'inventory/purchases/', 'item_purchase_links': 'inventory/purchases/',
    'digital_holdings': 'inventory/digital/', 'digital_phones': 'inventory/digital/',
    'digital_charges': 'inventory/digital/', 'digital_history': 'inventory/digital/',
    'photo_jobs': 'photo_processing.py', 'recognition_jobs': 'inventory/recognition/',
    'showcase_jobs': 'inventory/showcase/',
    'projects': 'inventory/migrations/remove_projects.py', 'stock_commitments': 'inventory/migrations/remove_projects.py',
    'stock_movements': 'inventory/migrations/remove_projects.py', 'stock_consumption': 'inventory/migrations/remove_projects.py',
    'project_schema': 'inventory/migrations/remove_projects.py', 'stock_item_events': 'inventory/items/',
    'stock_transfers': 'inventory/items/', 'item_version_restorations': 'inventory/items/',
    'book_lookups': 'inventory/items/',
    # F6 consumable actions reuse the item attribute documents/history; no new table.
    'items': 'inventory/items/', 'item_attributes': 'inventory/items/',
    'attribute_history': 'inventory/items/', 'locations': 'inventory/locations/',
    'candidate_merges': 'inventory/batches/',
    'batches': 'inventory/batches/', 'batch_feedback': 'inventory/batches/',
    'batch_seed_fingerprints': 'inventory/batches/',
    'item_showcases': 'inventory/showcase/', 'showcase_candidates': 'inventory/showcase/',
    'location_audits': 'inventory/audits/', 'location_audit_lines': 'inventory/audits/',
    'live_recordings': 'inventory/live/', 'live_recording_segments': 'inventory/live/',
    'live_backfill_jobs': 'inventory/live/', 'live_captures': 'inventory/live/',
    'live_recording_batches': 'inventory/live/',
    'history': 'inventory/_operations_impl.py', 'location_history': 'inventory/_operations_impl.py',
    'showcase_history': 'inventory/_operations_impl.py', 'operations': 'inventory/_operations_impl.py',
}
# SQLite accepts quoted identifiers and an optional schema before the table.
IDENT = r'''(?:"[^"]+"|'[^']+'|`[^`]+`|\[[^\]]+\]|[a-zA-Z_]\w*)'''
WRITE = re.compile(r'\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|'
                   r'UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s*('
                   + IDENT + r'(?:\s*\.\s*' + IDENT + r')?)', re.I)
DYNAMIC_ALLOW = re.compile(r'# inventory-sql: allow-dynamic ([\w,]+) -- (.+)')
JOB_TABLES = {'photo_jobs', 'recognition_jobs', 'showcase_jobs', 'batches', 'batch_feedback', 'live_backfill_jobs'}


def production_files():
    # Include future adapter directories too, without walking venv/data/test fixtures.
    def walk(folder):
        for path in sorted(folder.iterdir()):
            if path.name.startswith('.') or path.name in {'tests', 'data', 'artifacts', 'node_modules', '__pycache__'}:
                continue
            if path.is_dir():
                yield from walk(path)
            elif path.suffix == '.py':
                yield path
    return walk(ROOT)


def owned_nodes(tree):
    def walk(node, owner=None):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        yield owner, node
        for child in ast.iter_child_nodes(node):
            yield from walk(child, owner)
    return walk(tree)


# Quoted tokens are masked before comments are stripped: comment markers inside
# values/identifiers must never hide subsequent statements. Keep a lookup only
# to recover identifiers when a token occurs in a table-name position.
SQL_TOKENS = re.compile(r'''(?P<quoted>'(?:''|[^'])*'|"(?:""|[^"])*"|`(?:``|[^`])*`|\[[^\]]*\])|(?P<comment>--[^\n]*|/\*.*?\*/)''', re.S)
DDL = re.compile(r'\b(?P<kind>DROP\s+TABLE(?:\s+IF\s+EXISTS)?|ALTER\s+TABLE)\s*'
                 r'(?P<table>' + IDENT + r'(?:\s*\.\s*' + IDENT + r')?)', re.I)
# Numbered migrations own schema changes; legacy is the frozen pre-version bridge.
def migration_sql(path, owner):
    return (bool(re.fullmatch(r'inventory/migrations/[0-9]{4}_[a-zA-Z0-9_]+\.py', path))
            or (path == 'inventory/migrations/legacy.py' and owner == 'upgrade')
            or (path == 'inventory/migrations/runner.py' and owner in {'_execute', '_upgrade'})
            or (path == 'inventory/migrations/schema.py' and owner == 'compare_baseline'))


def masked_sql(sql):
    quoted = {}

    def mask(match):
        if match.lastgroup == 'comment':
            return match[0]
        key = f'__quoted_{len(quoted)}__'
        quoted[key] = match[0][1:-1]
        return '"' + key + '"'

    masked = SQL_TOKENS.sub(mask, sql)
    return re.sub(r'/\*.*?\*/|--[^\n]*', ' ', masked, flags=re.S), quoted


def table_name(value, quoted):
    name = re.split(r'\s*\.\s*', value)[-1].strip("\"'`[]")
    return quoted.get(name, name).lower()


def sql_tables(sql):
    sql, quoted = masked_sql(sql)
    for match in WRITE.finditer(sql):
        table = table_name(match[1], quoted)
        if table in OWNERS:
            yield table


def ddl_tables(sql):
    sql, quoted = masked_sql(sql)
    for match in DDL.finditer(sql):
        table = table_name(match['table'], quoted)
        if table in OWNERS:
            addition = (match['kind'].upper().startswith('ALTER')
                        and re.match(r'\s+ADD\s+COLUMN\b', sql[match.end():], re.I))
            yield table, bool(addition), match['kind'].upper().startswith('DROP')


def schema_addition_allowed(path, owner, table, addition, drop=False):
    if migration_sql(path, owner):
        return True
    if path == 'inventory/migrations/remove_projects.py' and owner == 'migrate':
        return drop and table in {'projects', 'stock_commitments', 'stock_consumption',
                                          'stock_movements', 'project_schema'}
    return False

def write_allowed(path, owner, table):
    if migration_sql(path, owner):
        return True
    boundary = OWNERS[table]
    if path == boundary or boundary.endswith('/') and path.startswith(boundary):
        return True
    if path == 'inventory/jobs/runner.py' and owner in {'_update', '_get', '_pending', '_recover'} and table in JOB_TABLES:
        return True  # Fixed table and column allowlists; lifecycle belongs to runner.
    if path == 'showcase_processing.py' and owner in {'discover', 'prepare'} and table == 'showcase_jobs':
        return True  # Domain discovery/tool-install hooks; no claiming or finishing.
    return False


def violations(source, path):
    tree = ast.parse(source)
    lines = source.splitlines()
    problems = []
    aliases = {}
    external = not path.startswith('inventory/')
    own_domain = path.split('/')[1] if not external else None

    def qualified(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return qualified(node.value) + '.' + node.attr
        if isinstance(node, ast.Call):
            return qualified(node.func)
        return ''

    def private(name):
        return name.startswith('inventory.') and any(p.startswith('_') for p in name.split('.')[1:])

    def forbidden_private(name):
        parts = name.split('.')
        return private(name) and (external or len(parts) > 1 and parts[1] in DOMAINS and parts[1] != own_domain)

    for owner, node in owned_nodes(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name.split('.')[0]] = alias.name if alias.asname else alias.name.split('.')[0]
                if forbidden_private(alias.name):
                    problems.append('private inventory import')
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if node.level:
                package = path.removesuffix('.py').split('/')[:-1]
                module = '.'.join(package[:len(package) - node.level + 1] + ([module] if module else []))
            for alias in node.names:
                name = module + '.' + alias.name
                aliases[alias.asname or alias.name] = name
                if forbidden_private(name) or external and module.startswith('inventory') and alias.name == '*':
                    problems.append('private inventory import')
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    aliases[target.id] = qualified(node.value)
        if isinstance(node, ast.Attribute) and (forbidden_private(qualified(node)) or external and node.attr == '_execute'):
            problems.append('private inventory access')
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr'
                and len(node.args) >= 2 and qualified(node.args[0]).startswith('inventory')):
            if not isinstance(node.args[1], ast.Constant) or forbidden_private(qualified(node.args[0]) + '.' + str(node.args[1].value)):
                problems.append('private inventory access')
        if (isinstance(node, ast.Call)
                and qualified(node.func) in {'importlib.import_module', '__import__'}
                and node.args and isinstance(node.args[0], ast.Constant) and forbidden_private(str(node.args[0].value))):
            problems.append('private inventory import')
        if path not in {'inventory/_operations_impl.py', 'inventory/context.py', 'operation_http.py'}:
            if isinstance(node, ast.Attribute) and node.attr == 'notifications':
                problems.append('direct worker notification')
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr'
                    and any(isinstance(a, ast.Constant) and a.value == 'notifications' for a in node.args[1:])):
                problems.append('direct worker notification')
        # Scan literal fragments too, so assigning SQL to a variable or building a
        # schema-qualified string cannot escape ownership checks.
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for table in sql_tables(node.value):
                if not write_allowed(path, owner, table):
                    problems.append(f'write outside owner: {table}')
            for table, addition, drop in ddl_tables(node.value):
                if not schema_addition_allowed(path, owner, table, addition, drop):
                    problems.append(f'schema change forbidden: {table}')
        if (isinstance(node, ast.Call)
                and qualified(node.func).rsplit('.', 1)[-1] in {'execute', 'executemany', 'executescript'}
                and (node.args or node.keywords)):
            sql = node.args[0] if node.args else node.keywords[0].value
            if (not isinstance(sql, ast.Constant) or not isinstance(sql.value, str)) and not migration_sql(path, owner):
                # Only the call's own or immediately preceding line can authorize
                # dynamic SQL; declarations name tables and explain bounded input.
                annotation = DYNAMIC_ALLOW.search('\n'.join(lines[max(0, node.lineno - 2):node.lineno]))
                if not annotation:
                    problems.append('dynamic SQL without allowlist')
                else:
                    fragments = ' '.join(n.value for n in ast.walk(sql)
                                         if isinstance(n, ast.Constant) and isinstance(n.value, str))
                    ddl = re.search(r'\b(DROP|ALTER)\s+TABLE\b', fragments, re.I)
                    addition = ddl and ddl[1].upper() == 'ALTER' and re.search(r'\bADD\s+COLUMN\b', fragments, re.I)
                    for table in annotation[1].split(','):
                        if ddl and not schema_addition_allowed(path, owner, table, addition, ddl[1].upper() == 'DROP'):
                            problems.append(f'schema change forbidden: {table}')
                        if table not in OWNERS or not write_allowed(path, owner, table):
                            problems.append(f'dynamic SQL outside owner: {table}')
    return problems


def test_production_boundaries():
    failures = {str(path.relative_to(ROOT)): violations(path.read_text(), path.relative_to(ROOT).as_posix())
                for path in production_files()}
    assert {path: errors for path, errors in failures.items() if errors} == {}
    assert not (ROOT / 'operation_receipts.py').exists()
    assert operations.__all__ == ['apply']
    for name in ('find_receipt', 'save_receipt', 'record_history', 'payload_digest',
                 '_find_receipt', '_save_receipt', '_record_history', '_reason', '_expect_version'):
        assert not hasattr(operations, name)


@pytest.mark.parametrize('source', [
    'from inventory import operations; operations._reason(ctx, "reason")',
    'from inventory import operations as ops; ops._reason(ctx, "reason")',
    'import inventory.operations as ops; ops._reason(ctx, "reason")',
    'import inventory.operations; inventory.operations._reason(ctx, "reason")',
    'from inventory import _operations_impl as ops',
    'import inventory._operations_impl',
    'from inventory._operations_impl import apply',
    'from inventory.items.service import _write',
    'from importlib import import_module; import_module("inventory._operations_impl")',
    'from inventory import operations; helpers = operations; helpers._reason(ctx, "reason")',
    'from inventory import operations; getattr(operations, "_reason")(ctx, "reason")',
    'from inventory.items.service import CreateItem; CreateItem(payload)._execute(ctx)',
])
def test_private_implementation_bypasses_are_rejected(source):
    assert any('private inventory' in problem for problem in violations(source, 'future_adapter/route.py'))


@pytest.mark.parametrize('table', list(OWNERS))
@pytest.mark.parametrize('sql', [
    'REPLACE INTO {table}(id) VALUES (?)',
    "REPLACE INTO 'main'.'{table}'(id) VALUES (?)",
    'INSERT OR REPLACE INTO "{table}"(id) VALUES (?)',
    'UPDATE main."{table}" SET id=?',
    'UPDATE OR REPLACE `main`.`{table}` SET id=?',
    'DELETE FROM [main].[{table}] WHERE id=?',
    'INSERT /* comment */ INTO "main"."{table}"(id) VALUES (?)',
])
def test_sql_write_spellings_cannot_bypass_ownership(table, sql):
    source = 'conn.execute(' + repr(sql.format(table=table)) + ', (value,))'
    assert f'write outside owner: {table}' in violations(source, 'future_adapter/route.py')


@pytest.mark.parametrize('expression', [
    'f"INSERT INTO {table}(id) VALUES (?)"',
    '"REPLACE INTO " + table + "(id) VALUES (?)"',
    '"UPDATE %s SET id=?" % table',
    '"DELETE FROM {} WHERE id=?".format(table)',
    'sql',
])
def test_dynamic_sql_requires_an_explicit_bounded_allowlist(expression):
    source = 'conn.execute(' + expression + ', (value,))'
    assert 'dynamic SQL without allowlist' in violations(source, 'inventory/items/service.py')
    allowed = '# inventory-sql: allow-dynamic items -- columns are a fixed field whitelist\n' + source
    assert violations(allowed, 'inventory/items/service.py') == []
    assert 'dynamic SQL outside owner: items' in violations(allowed, 'route.py')


@pytest.mark.parametrize('source', [
    'conn.execute(sql=f"REPLACE INTO {table}(id) VALUES (?)")',
    'execute = conn.execute; execute(f"DELETE FROM {table}")',
])
def test_dynamic_sql_via_keyword_or_bound_method_is_rejected(source):
    assert 'dynamic SQL without allowlist' in violations(source, 'future_adapter/route.py')


@pytest.mark.parametrize('table', list(OWNERS))
def test_kernel_members_cannot_write_another_owners_tables(table):
    source = 'conn.execute("REPLACE INTO ' + table + '(id) VALUES (?)", (value,))'
    assert f'write outside owner: {table}' in violations(source, 'inventory/commands.py')
    if OWNERS[table].endswith('.py'):
        assert violations(source, OWNERS[table] + '_copy.py')


def test_commands_cannot_wake_workers_even_indirectly():
    for statement in ('ctx.notifications["batches"]()', 'wake = ctx.notifications.get("batches"); wake()',
                      'getattr(ctx, "notifications")["batches"]()'):
        assert 'direct worker notification' in violations('def _execute(self, ctx):\n    ' + statement,
                                                          'inventory/batches/service.py')
    assert violations('def _execute(self, ctx):\n    ctx._notify("batches")', 'inventory/batches/service.py') == []


def test_domains_only_import_other_domain_public_service_api():
    violations = []
    for path in (ROOT / 'inventory').rglob('*.py'):
        own = path.relative_to(ROOT / 'inventory').parts[0]
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                names, module = node.names, node.module
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split('.')
                    if len(parts) > 2 and parts[0] == 'inventory' and parts[1] in DOMAINS and parts[1] != own:
                        assert parts[2:] == ['service'], (path, alias.name)
                continue
            else:
                continue
            parts = module.split('.')
            if len(parts) > 1 and parts[0] == 'inventory' and parts[1] in DOMAINS and parts[1] != own:
                # Declarative wire models may compose another domain's public
                # schema; executable services still use only public service APIs.
                if (path.name == 'schema.py' and parts[2:] == ['schema']
                        and all(not name.name.startswith('_') for name in names)):
                    continue
                if parts[2:] != ['service'] or any(name.name.startswith('_') for name in names):
                    violations.append((str(path.relative_to(ROOT)), module))
    assert violations == []


def test_receipt_comparison_and_candidate_id_rule_have_one_owner():
    receipts, candidates = [], []
    for path in [*ROOT.glob('*.py'), *(ROOT / 'inventory').rglob('*.py')]:
        source = path.read_text()
        if 'SELECT * FROM operations WHERE id=' in source:
            receipts.append(path.relative_to(ROOT).as_posix())
        if '候选编号已使用' in source:
            candidates.append(path.relative_to(ROOT).as_posix())
    assert receipts == ['inventory/_operations_impl.py']
    assert candidates == ['inventory/items/service.py']


def test_http_routes_cannot_notify_workers_and_all_mcp_tools_use_guard():
    for filename in ('app.py', 'agent_api.py', 'locations.py', 'batches.py', 'item_showcase.py', 'recognition.py'):
        tree = ast.parse((ROOT / filename).read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef) or not fn.decorator_list:
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    assert not node.func.attr.startswith('wake_'), (filename, fn.name)
                    assert ast.unparse(node.func) != 'wake.set', (filename, fn.name)
    tree = ast.parse((ROOT / 'inventory_mcp.py').read_text())
    direct_registrations = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                            and isinstance(node.func, ast.Attribute) and ast.unparse(node.func) == 'mcp.tool']
    assert len(direct_registrations) == 1  # The shared guarded registrar is the only direct SDK registration.
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in fn.decorator_list:
                assert not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                            and ast.unparse(decorator.func) == 'mcp.tool'), fn.name


@pytest.mark.parametrize('sql', [
    "SELECT '--'; DELETE FROM items",
    "SELECT '/*'; DELETE FROM items",
    "SELECT 'it''s -- text'; DELETE FROM items",
    'SELECT "--"; DELETE FROM items',
    'INSERT INTO"items"(id) VALUES (?)',
    'INSERT INTO`items`(id) VALUES (?)',
    'INSERT INTO"main".items(id) VALUES (?)',
])
def test_sql_literals_and_adjacent_quoted_identifiers_do_not_hide_writes(sql):
    assert 'write outside owner: items' in violations('conn.executescript(' + repr(sql) + ')', 'route.py')


def test_sql_literal_contents_and_real_comments_are_not_statements():
    assert list(sql_tables("SELECT 'DELETE FROM items', 'it''s -- text' /* DELETE FROM items */ -- DROP TABLE items")) == []


@pytest.mark.parametrize('sql', ['DROP TABLE items', 'DROP TABLE IF EXISTS"main".items',
                                 'ALTER TABLE`items` RENAME TO other', 'ALTER TABLE items ADD COLUMN extra TEXT'])
@pytest.mark.parametrize('path', ['route.py', 'inventory/items/service.py'])
def test_protected_ddl_is_rejected_even_in_owning_domain(sql, path):
    assert 'schema change forbidden: items' in violations('conn.execute(' + repr(sql) + ')', path)


def test_schema_exception_only_allows_existing_additive_migrations():
    for sql in ('DROP TABLE locations', 'ALTER TABLE locations RENAME TO other'):
        source = 'def initialize(ctx, logger):\n    conn.execute(' + repr(sql) + ')'
        assert 'schema change forbidden: locations' in violations(source, 'inventory/locations/service.py')


@pytest.mark.parametrize('source', [
    'from inventory.items import service as s; s._write(ctx, data)',
    'import inventory.items.service as s; s._write(ctx, data)',
    'from inventory.items import service as s; s.CreateItem(data)._execute(ctx)',
    'from inventory.items import service as s; cmd = s.CreateItem(data); cmd._execute(ctx)',
    'from ..items import service as s; s._write(ctx, data)',
    'from inventory.items import service as s; getattr(s, "_write")(ctx, data)',
])
def test_cross_domain_private_attributes_cannot_hide_behind_module_alias(source):
    assert 'private inventory access' in violations(source, 'inventory/batches/service.py')
    assert violations(source, 'inventory/items/service.py') == []


def test_retirement_ddl_exception_only_drops_legacy_project_tables():
    path = 'inventory/migrations/remove_projects.py'
    for table in ('projects', 'stock_commitments', 'stock_movements', 'stock_consumption', 'project_schema'):
        source = 'def migrate(conn):\n    conn.execute("DROP TABLE ' + table + '")'
        assert violations(source, path) == []
        rename = 'def migrate(conn):\n    conn.execute("ALTER TABLE ' + table + ' RENAME TO other")'
        assert f'schema change forbidden: {table}' in violations(rename, path)
    for table in ('items', 'history', 'stock_item_events', 'stock_transfers'):
        source = 'def migrate(conn):\n    conn.execute("DROP TABLE ' + table + '")'
        assert f'schema change forbidden: {table}' in violations(source, path)
