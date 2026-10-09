"""The domain layer must not depend on its entry points (ADR-0008)."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {'flask', 'werkzeug', 'app', 'agent_api', 'batches', 'recognition', 'manage',
             'inventory_mcp', 'operation_receipts', 'photo_processing', 'attributes'}


def imported_roots(path):
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            yield from (alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split('.')[0]


def test_inventory_package_imports_no_entry_point_or_web_framework():
    violations = [f'{path.relative_to(ROOT)} imports {name}'
                  for path in sorted((ROOT / 'inventory').rglob('*.py'))
                  for name in imported_roots(path) if name in FORBIDDEN]
    assert violations == []
