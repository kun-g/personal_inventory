"""ADR-0008 boundaries, including negative examples for each forbidden bypass."""
import ast
from pathlib import Path
import re

import pytest

from inventory import operations

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = {'items', 'locations', 'batches', 'showcase'}
OWNERS = {
    'items': 'inventory/items/', 'locations': 'inventory/locations/',
    'batches': 'inventory/batches/', 'batch_feedback': 'inventory/batches/',
    'item_showcases': 'inventory/showcase/', 'showcase_candidates': 'inventory/showcase/',
    'history': 'inventory/_operations_impl.py', 'location_history': 'inventory/_operations_impl.py',
    'showcase_history': 'inventory/_operations_impl.py', 'operations': 'inventory/_operations_impl.py',
}
# SQLite accepts quoted identifiers and an optional schema before the table.
IDENT = r'''(?:"[^"]+"|'[^']+'|`[^`]+`|\[[^\]]+\]|[a-zA-Z_]\w*)'''
WRITE = re.compile(r'\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|'
                   r'UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+('
                   + IDENT + r'(?:\s*\.\s*' + IDENT + r')?)', re.I)
DYNAMIC_ALLOW = re.compile(r'# inventory-sql: allow-dynamic ([\w,]+) -- (.+)')
LEGACY_BATCH_WORKERS = {('batches.py', 'run_one'), ('batches.py', 'run_feedback'), ('batches.py', 'install')}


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


def sql_tables(sql):
    sql = re.sub(r'/\*.*?\*/|--[^\n]*', ' ', sql, flags=re.S)
    for match in WRITE.finditer(sql):
        table = re.split(r'\s*\.\s*', match[1])[-1].strip("\"'`[]").lower()
        if table in OWNERS:
            yield table


def write_allowed(path, owner, table):
    boundary = OWNERS[table]
    if path == boundary or boundary.endswith('/') and path.startswith(boundary):
        return True
    if (path, owner) in LEGACY_BATCH_WORKERS and table in {'batches', 'batch_feedback'}:
        return True  # Deferred runner, never an adapter or another domain's table.
    return path == 'inventory/migrations/audit.py' and owner == 'migrate' and table in {
        'history', 'location_history', 'showcase_history', 'operations'}


def violations(source, path):
    tree = ast.parse(source)
    lines = source.splitlines()
    problems = []
    aliases = {}
    external = not path.startswith('inventory/')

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

    for owner, node in owned_nodes(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name.split('.')[0]] = alias.name if alias.asname else alias.name.split('.')[0]
                if external and private(alias.name):
                    problems.append('private inventory import')
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            for alias in node.names:
                name = module + '.' + alias.name
                aliases[alias.asname or alias.name] = name
                if external and (private(name) or module.startswith('inventory') and alias.name == '*'):
                    problems.append('private inventory import')
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    aliases[target.id] = qualified(node.value)
        if external and isinstance(node, ast.Attribute) and (private(qualified(node)) or node.attr == '_execute'):
            problems.append('private inventory access')
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr'
                and len(node.args) >= 2 and qualified(node.args[0]).startswith('inventory')):
            if not isinstance(node.args[1], ast.Constant) or private(qualified(node.args[0]) + '.' + str(node.args[1].value)):
                problems.append('private inventory access')
        if (external and isinstance(node, ast.Call)
                and qualified(node.func) in {'importlib.import_module', '__import__'}
                and node.args and isinstance(node.args[0], ast.Constant) and private(str(node.args[0].value))):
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
        if (isinstance(node, ast.Call)
                and qualified(node.func).rsplit('.', 1)[-1] in {'execute', 'executemany', 'executescript'}
                and (node.args or node.keywords)):
            sql = node.args[0] if node.args else node.keywords[0].value
            if not isinstance(sql, ast.Constant) or not isinstance(sql.value, str):
                # Only the call's own or immediately preceding line can authorize
                # dynamic SQL; declarations name tables and explain bounded input.
                annotation = DYNAMIC_ALLOW.search('\n'.join(lines[max(0, node.lineno - 2):node.lineno]))
                if not annotation:
                    problems.append('dynamic SQL without allowlist')
                else:
                    for table in annotation[1].split(','):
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
