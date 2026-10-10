"""The domain layer must not depend on its entry points (ADR-0008)."""
import ast
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {'flask', 'werkzeug', 'app', 'agent_api', 'batches', 'recognition', 'manage',
             'inventory_mcp', 'operation_receipts', 'photo_processing', 'attributes', 'web'}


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


def test_production_code_has_no_bare_abort():
    # Use tracked source paths so local data, virtualenvs and artifacts cannot
    # weaken the rule or be scanned as application code. New adapters count too.
    paths = subprocess.check_output(
        ['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z', '*.py'],
        cwd=ROOT).decode().split('\0')
    violations = []
    for name in filter(None, paths):
        if name.startswith('tests/'):
            continue
        for node in ast.walk(ast.parse((ROOT / name).read_text(encoding='utf-8'))):
            if isinstance(node, ast.Call) and (
                    isinstance(node.func, ast.Name) and node.func.id == 'abort'
                    or isinstance(node.func, ast.Attribute) and node.func.attr == 'abort'):
                violations.append(f'{name}:{node.lineno}')
            if isinstance(node, ast.ImportFrom) and node.module in ('flask', 'werkzeug.exceptions'):
                if any(alias.name == 'abort' for alias in node.names):
                    violations.append(f'{name}:{node.lineno} imports abort')
    assert violations == []
