"""Forward-only SQLite upgrades, with a locked backup and atomic failure boundary."""
from contextlib import closing
import importlib.util
from pathlib import Path
import re
import sqlite3

from inventory.backups import snapshot

DIRECTORY = Path(__file__).parent
NAME = re.compile(r'([0-9]{4})_[a-zA-Z0-9_]+\.(sql|py)\Z')


def migration_files():
    files = sorted(path for path in DIRECTORY.iterdir() if path.name[:1].isdigit())
    numbers = []
    for path in files:
        match = NAME.fullmatch(path.name)
        if not path.is_file() or not match:
            raise ValueError(f'无效迁移文件名：{path.name}')
        numbers.append(int(match[1]))
    if not numbers or numbers != list(range(1, len(files) + 1)):
        raise ValueError('迁移编号必须从 0001 开始、唯一且连续')
    return files


def statements(script):
    """Split with SQLite's parser (including triggers), never executescript's COMMIT."""
    pending = ''
    for char in script:
        pending += char
        if char == ';' and sqlite3.complete_statement(pending):
            yield pending.strip()
            pending = ''
    if pending.strip():
        # execute accepts a final statement without a semicolon, and comments.
        yield pending.strip()


def _definition(sql):
    """Compare historical CREATE SQL without formatting or table-column order.

    ALTER ADD may put usage_frequency after version; named-column callers support
    both layouts. Quoted literals, constraints and trigger bodies stay significant.
    """
    tokens = re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`[^`]*`|\[[^\]]*\]|\S", sql)
    compact = ''.join(token if token[0] in "'\"`[" else token.lower() for token in tokens)
    if not compact.startswith('createtable'):
        return compact
    start = compact.index('(')
    parts, part, depth = [], '', 0
    for token in tokens[tokens.index('(') + 1:-1]:
        # Quoted strings are single tokens, so their parentheses/commas are opaque.
        if token == ',' and depth == 0:
            parts.append(part)
            part = ''
            continue
        if token == '(':
            depth += 1
        elif token == ')':
            depth -= 1
        part += token if token[0] in "'\"`[" else token.lower()
    parts.append(part)
    return compact[:start] + '(' + ','.join(sorted(parts)) + ')'


def baseline_problems(conn, baseline):
    """Fail closed on unknown schemas; never repair a database while adopting v1."""
    with closing(sqlite3.connect(':memory:')) as reference:
        for sql in statements(baseline.read_text(encoding='utf-8')):
            reference.execute(sql)
        expected = {(r[0], r[1]): _definition(r[2]) for r in reference.execute(
            'SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL')}
    actual = {(r[0], r[1]): _definition(r[2]) for r in conn.execute(
        'SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL')}
    return sorted(name for kind, name in expected.keys() | actual.keys()
                  if expected.get((kind, name)) != actual.get((kind, name)))


def _status(conn, files):
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    if version < 0 or version > len(files):
        raise ValueError(f'数据库结构版本 {version} 超出当前程序支持范围 0..{len(files)}')
    nonempty = conn.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone() is not None
    return dict(current_version=version, target_version=len(files),
                pending=[file.name for file in files[version:]],
                legacy_objects=baseline_problems(conn, files[0]) if version == 0 and nonempty else [],
                nonempty=nonempty)


def schema_status(conn):
    """Read schema compatibility for restore/inspection without adopting or repairing it."""
    return _status(conn, migration_files())


def _authorize(action, first, second, database, trigger):
    # The runner alone owns commit/rollback and the version stamp, even for Python
    # migrations accidentally using commit(), a connection context, or executescript().
    if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
                  sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and second is not None and first.lower() in {
            'user_version', 'foreign_keys', 'journal_mode', 'writable_schema'}:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _execute(conn, file):
    conn.set_authorizer(_authorize)
    try:
        if file.suffix == '.sql':
            for sql in statements(file.read_text(encoding='utf-8')):
                conn.execute(sql)
        else:
            spec = importlib.util.spec_from_file_location(f'inventory_migration_{file.stem}', file)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.migrate(conn)
    finally:
        conn.set_authorizer(None)


def migrate(path, *, dry_run=False, legacy=False):
    """Upgrade a database file; dry-run never creates it or changes schema/data.

    One outer transaction covers the entire invocation, with a savepoint per
    numbered migration. Any failure rolls back all versions in this invocation.
    A nonempty v0 database may only adopt baseline after a structural check;
    legacy=True explicitly opts into the frozen pre-versioned upgrade logic.
    """
    files = migration_files()
    database = Path(path).resolve()
    result = dict(current_version=0, target_version=len(files), pending=[],
                  applied=[], backup=None, dry_run=dry_run, legacy=legacy, legacy_objects=[])
    if dry_run and not database.exists():
        result['pending'] = [file.name for file in files]
        return result
    if not dry_run:
        database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    mode = 'ro' if dry_run else 'rwc'
    with closing(sqlite3.connect(database.as_uri() + f'?mode={mode}', uri=True, timeout=20)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        with conn:
            conn.execute('BEGIN' if dry_run else 'BEGIN IMMEDIATE')
            status = _status(conn, files)
            nonempty = status.pop('nonempty')
            result.update(status)
            version, problems = status['current_version'], status['legacy_objects']
            if problems and not legacy:
                raise ValueError('旧库结构不完整或不兼容（' + ', '.join(problems)
                                 + '）；请先备份并运行 manage.py migrate --legacy --data <目录>')
            if dry_run or version == len(files):
                return result
            if nonempty:
                result['backup'] = snapshot(database, prefix=f'pre-migration-{len(files)}')
            for number, file in enumerate(files[version:], version + 1):
                conn.execute('SAVEPOINT migration_step')
                if number == 1 and nonempty:
                    if problems:
                        from inventory.migrations.legacy import upgrade
                        conn.set_authorizer(_authorize)
                        try:
                            upgrade(conn, file)
                        finally:
                            conn.set_authorizer(None)
                        remaining = baseline_problems(conn, file)
                        if remaining:
                            raise ValueError('legacy 升级后结构仍不兼容：' + ', '.join(remaining))
                else:
                    _execute(conn, file)
                if conn.execute('PRAGMA foreign_key_check').fetchone() is not None:
                    raise sqlite3.IntegrityError('迁移后外键检查失败')
                conn.execute(f'PRAGMA user_version={number}')
                conn.execute('RELEASE migration_step')
                result['applied'].append(file.name)
    return result
