"""Enforce ADR-0008 boundaries and the former assessment §13 failure seams."""
import ast
from pathlib import Path
import re

from inventory import operations

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = {'items', 'locations', 'batches', 'showcase'}
PROTECTED = r'(?:items|locations|history|location_history|operations|item_showcases|showcase_candidates|showcase_history|batches|batch_feedback)'
WRITE = re.compile(r'\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM)\s+' + PROTECTED + r'\b', re.I)
# The job-runner migration is explicitly deferred. Only these existing worker and
# schema functions may still update batch job state; routes have no exemption.
LEGACY_BATCH_WORKERS = {('batches.py', 'run_one'), ('batches.py', 'run_feedback'), ('batches.py', 'install')}


def functions_with_strings(tree):
    def walk(node, owner=None):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield owner, node.value
        for child in ast.iter_child_nodes(node):
            yield from walk(child, owner)
    return walk(tree)


def test_adapters_cannot_write_inventory_tables_or_own_receipt_protocol():
    violations = []
    files = [*ROOT.glob('*.py'), *(ROOT / 'web').rglob('*.py')]
    for path in files:
        tree = ast.parse(path.read_text())
        relative = path.relative_to(ROOT).as_posix()
        for owner, sql in functions_with_strings(tree):
            if WRITE.search(sql) and (relative, owner) not in LEGACY_BATCH_WORKERS:
                violations.append(f'{relative}:{owner} writes a kernel table')
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('inventory.'):
                assert all(not name.name.startswith('_') for name in node.names), relative
    assert violations == []
    assert not (ROOT / 'operation_receipts.py').exists()
    assert operations.__all__ == ['apply']
    for name in ('find_receipt', 'save_receipt', 'record_history', 'payload_digest'):
        assert not hasattr(operations, name)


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
    assert receipts == ['inventory/operations.py']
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


def test_domain_table_writes_have_a_single_domain_owner():
    owners = {'items': 'items', 'locations': 'locations', 'batches': 'batches',
              'batch_feedback': 'batches', 'item_showcases': 'showcase', 'showcase_candidates': 'showcase'}
    for path in (ROOT / 'inventory').rglob('*.py'):
        own = path.relative_to(ROOT / 'inventory').parts[0]
        for _, sql in functions_with_strings(ast.parse(path.read_text())):
            for table, domain in owners.items():
                if re.search(r'\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM)\s+' + table + r'\b', sql, re.I):
                    assert own == domain, (path, table)
