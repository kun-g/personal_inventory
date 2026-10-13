"""Previewable inventory maintenance, Obsidian import and consistent backups."""
import argparse
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import uuid
import warnings
import zipfile

import yaml
from app import create_app, now
from inventory.context import Context
from inventory.operations import apply as apply_operation
from inventory.items.service import NormalizeCategory
from inventory.errors import DomainError
from inventory.db import connect, migrate
from inventory.migrations.runner import schema_status
from categories import category_values, suggest_category
from locations import UNLOCATED


def transaction_item(conn, payload, fields, editing):
    return apply_operation(Context(conn, actor='cli'), NormalizeCategory(payload))


def unique_confirmation_ids(pairs):
    confirmations = {}
    for item_id, category in pairs:
        if item_id in confirmations:
            raise ValueError(f'确认文件的物品 id 重复：{item_id}')
        confirmations[item_id] = category
    return confirmations


def normalize_categories(data, apply=False, confirmed=None):
    """Preview all records; apply explicit confirmations or deterministic mappings."""
    database = (Path(data).resolve() / 'inventory.sqlite3').as_uri()
    # Do not create an app: startup changes job states and starts worker threads.
    with closing(sqlite3.connect(database + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        items = [dict(row) for row in conn.execute('SELECT id,name,model,category,version FROM items ORDER BY name,id')]
    confirmations = json.loads(Path(confirmed).read_text(encoding='utf-8'),
                               object_pairs_hook=unique_confirmation_ids) if confirmed is not None else {}
    if not isinstance(confirmations, dict):
        raise ValueError('确认文件必须是 {物品id: 分类} 的 JSON 对象')
    item_ids = {item['id'] for item in items}
    allowed = category_values(leaves_only=True)
    for item_id, category in confirmations.items():
        if item_id not in item_ids:
            raise ValueError(f'确认文件的物品不存在：{item_id}')
        if not isinstance(category, str) or category not in allowed:
            raise ValueError(f'确认文件的分类必须是表内二级分类或没有二级的一级分类：{item_id}')
    rows = []
    for item in items:
        target, basis, confirmation = suggest_category(item['name'], item['model'], item['category'])
        user_confirmed = item['id'] in confirmations
        if user_confirmed:
            target, basis, confirmation = confirmations[item['id']], '用户确认（覆盖自动建议）', False
        rows.append(dict(id=item['id'], name=item['name'], original_category=item['category'],
                         suggested_category=target, basis=basis, needs_confirmation=confirmation,
                         confirmed=user_confirmed, changed=target != item['category'],
                         attempted=False, applied=False, error=None))
    fatal_error = None
    if apply:
        active_row = None
        try:
            migrate(Path(data) / 'inventory.sqlite3')
            with closing(sqlite3.connect(database + '?mode=rw', uri=True, timeout=20)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute('PRAGMA foreign_keys=ON')
                for item, row in zip(items, rows):
                    if not row['changed'] or row['needs_confirmation']:
                        continue
                    active_row = row
                    row['attempted'] = True
                    reason = '分类归一；原分类：' + json.dumps(item['category'], ensure_ascii=False)
                    if row['confirmed']:
                        reason += '；用户确认'
                    payload = dict(id=item['id'], version=item['version'], operation_id=str(uuid.uuid4()),
                                   category=row['suggested_category'], reason=reason)
                    try:
                        # transaction_item commits each successful item and rolls back its own failures.
                        transaction_item(conn, payload, {'category': row['suggested_category']}, editing=True)
                        row['applied'] = True
                    except DomainError as exc:
                        row['error'] = dict(code='conflict' if exc.status == 409 else 'write_failed',
                                            message=exc.message)
                    active_row = None
        except Exception as exc:
            # System/storage failures and unexpected bugs must stop further writes.
            fatal_error = dict(code='write_failed', message=f'{type(exc).__name__}: {exc}')
            if active_row is not None:
                active_row['error'] = fatal_error
    return dict(total=len(rows), changed=sum(r['changed'] for r in rows),
                needs_confirmation=sum(r['needs_confirmation'] for r in rows),
                confirmed=sum(r['confirmed'] for r in rows), applied=sum(r['applied'] for r in rows),
                failed=sum(r['error'] is not None for r in rows),
                aborted=fatal_error is not None, fatal_error=fatal_error, items=rows)


def read_notes(source):
    notes = []
    for path in sorted(Path(source).glob('*.md')):
        raw = path.read_text(encoding='utf-8')
        meta = {}
        if raw.startswith('---\n'):
            parts = raw.split('---', 2)
            if len(parts) >= 3:
                loaded = yaml.safe_load(parts[1])
                if isinstance(loaded, dict):
                    meta = loaded
        notes.append((path.resolve(), raw, meta))
    return notes


def import_notes(app, source, apply=False):
    from inventory.items.maintenance import ImportNotes, preview_import
    notes = [(str(path), raw, meta) for path, raw, meta in read_notes(source)]
    with app.app_context():
        if not apply:
            return preview_import(app.db(), notes)
        return apply_operation(Context(app.db(), actor='cli'), ImportNotes({'notes': notes})).value


def import_from_directory(data, source, *, apply=False):
    """CLI import preview is read-only, including for an as-yet nonexistent store."""
    if apply:
        return import_notes(create_app(data), source, apply=True)
    from inventory.items.maintenance import preview_import
    notes = [(str(path), raw, meta) for path, raw, meta in read_notes(source)]
    database = Path(data) / 'inventory.sqlite3'
    if not database.exists():
        return dict(found=len(notes), new=len(notes), existing=0, applied=False)
    with closing(connect(database, readonly=True)) as conn:
        return preview_import(conn, notes)


def backup(data, target):
    data = Path(data).resolve()
    target = Path(target).resolve()
    if target.exists():
        raise ValueError('备份目标已存在，请使用新文件名')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        snapshot = Path(temp) / 'inventory.sqlite3'
        with closing(connect(data / 'inventory.sqlite3', readonly=True)) as source:
            with closing(sqlite3.connect(snapshot)) as destination:
                source.backup(destination)
                schema_version = destination.execute('PRAGMA user_version').fetchone()[0]
            from inventory.backups import missing_evidence
            missing = missing_evidence(source, data)
            if missing:
                raise ValueError('备份缺少引用的购买证据')
        try:
            with zipfile.ZipFile(target, 'x', zipfile.ZIP_DEFLATED) as archive:
                archive.write(snapshot, 'inventory.sqlite3')
                for path in (data / 'photos').glob('*'):
                    if path.is_file() and not path.name.endswith('.tmp'):
                        archive.write(path, 'photos/' + path.name)
                from inventory.backups import evidence_members
                for arcname, path in evidence_members(data):
                    archive.write(path, arcname)
                archive.writestr('backup.json', json.dumps({'version': 1, 'created_at': now(),
                                                          'schema_version': schema_version}))
            target.chmod(0o600)
        except Exception:
            target.unlink(missing_ok=True)
            raise
    return target


def restore(archive_path, target):
    target = Path(target).resolve()
    if target.exists():
        raise ValueError('恢复目录必须尚不存在，避免覆盖现有库存')
    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())
        if 'inventory.sqlite3' not in names or 'backup.json' not in names:
            raise ValueError('无效备份')
        metadata = json.loads(archive.read('backup.json'))
        if not isinstance(metadata, dict):
            raise ValueError('无效备份元数据')
        from inventory.backups import member_allowed
        for name in names:
            path = Path(name)
            if path.is_absolute() or '..' in path.parts or not member_allowed(name):
                raise ValueError('备份包含非法路径' if path.is_absolute() or '..' in path.parts else '备份包含不支持的文件')
        target.mkdir(parents=True, mode=0o700)
        archive.extractall(target)
    with closing(connect(target / 'inventory.sqlite3', readonly=True)) as conn:
        if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('数据库完整性检查失败')
        status = schema_status(conn)
        schema_version = status['current_version']
        if ('schema_version' in metadata
                and (type(metadata['schema_version']) is not int or metadata['schema_version'] != schema_version)):
            raise ValueError('备份声明的结构版本与数据库不一致')
        if status['extra_objects']:
            warnings.warn('旧备份已恢复；多出的结构对象需要人工清理：' + ', '.join(status['extra_objects']), stacklevel=2)
        elif status['legacy_objects']:
            warnings.warn(f'旧备份已恢复；启动前请运行 manage.py migrate --legacy --data {target}', stacklevel=2)
        if status['legacy_objects'] and not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'").fetchone():
            return target
        for (photo_json,) in conn.execute('SELECT photos FROM items'):
            for photo in json.loads(photo_json):
                if not (target / 'photos' / photo).is_file():
                    table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='photo_jobs'").fetchone()
                    row = conn.execute('SELECT original FROM photo_jobs WHERE id=?', (photo,)).fetchone() if table else None
                    if not row or not (target / 'photos' / row[0]).is_file():
                        raise ValueError('备份缺少引用的照片')
        from inventory.backups import missing_evidence
        missing = missing_evidence(conn, target)
        if missing:
            raise ValueError('备份缺少引用的购买证据')
    return target


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    import purchase_references
    purchase_references.configure(sub)
    import digital_holdings
    digital_holdings.configure(sub)
    imp = sub.add_parser('import-obsidian')
    imp.add_argument('source')
    imp.add_argument('--apply', action='store_true')
    imp.add_argument('--data', default='data')
    bak = sub.add_parser('backup')
    bak.add_argument('target')
    bak.add_argument('--data', default='data')
    res = sub.add_parser('restore')
    res.add_argument('archive')
    res.add_argument('target')
    norm = sub.add_parser('normalize-categories', help='预览分类归一，支持用户确认清单')
    norm.add_argument('--data', help='数据目录；--apply 必须显式指定')
    norm.add_argument('--confirmed', help='用户核对的 JSON 文件：{物品id: 分类}；需填二级或无二级的一级；未列出的映射明确改动仍会写入')
    norm.add_argument('--apply', action='store_true', help='写入用户已确认或映射明确的改动，其余跳过')
    retire = sub.add_parser('remove-projects', help='备份后删除项目专用表；不启动应用或后台任务')
    retire.add_argument('--data', required=True, help='显式指定数据目录')
    mode = retire.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run', action='store_true', help='只读列出待删除表及行数')
    mode.add_argument('--apply', action='store_true', help='自动备份数据库后事务删表')
    purge = sub.add_parser('purge-live-recordings', help='批次核对完成满 30 天后删除原始录像；删除前写日志')
    purge.add_argument('--data', required=True, help='显式指定数据目录，避免误删默认库存')
    mig = sub.add_parser('migrate', help='检查或执行版本化迁移；不启动应用或任务')
    mig.add_argument('--data', default=os.environ.get('INVENTORY_DATA', 'data'))
    mig.add_argument('--dry-run', action='store_true', help='只读列出待执行迁移')
    mig.add_argument('--legacy', action='store_true', help='显式补齐版本化之前的旧库，先备份再事务升级')
    timeline = sub.add_parser('timeline', help='合并请求、领域事件和客户端事件，按本地时间输出')
    timeline.add_argument('--data', default=os.environ.get('INVENTORY_DATA', 'data'))
    chosen = timeline.add_mutually_exclusive_group(required=True)
    chosen.add_argument('--recording', help='只看这一次录像')
    chosen.add_argument('--since', help='只看这个时间之后。不带时区按服务器本地时间，例如 2026-10-12 16:28')
    preview = sub.add_parser('preview-attribute-types', help='按名称和已有属性预览物品类型建议，不写库')
    preview.add_argument('--data', required=True, help='显式指定数据目录')
    args = parser.parse_args(argv)
    if args.command.startswith('purchase-'):
        try:
            result = purchase_references.run(args)
        except (OSError, ValueError, sqlite3.Error, DomainError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == 'digital-import':
        try:
            result = digital_holdings.run(args)
        except (OSError, ValueError, sqlite3.Error, DomainError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == 'purge-live-recordings':
        from inventory.context import Context
        from inventory.live.recordings import ConfirmPurge, PurgeRecordings, discard_files
        from inventory.operations import apply as apply_operation
        data = Path(args.data).resolve()
        database = data / 'inventory.sqlite3'
        try:
            migrate(database)
            with closing(connect(database)) as conn:
                result = apply_operation(Context(conn, actor='cli', data_dir=data), PurgeRecordings({}))
                removed = discard_files(data, result.value['removed'])
                confirmed = apply_operation(
                    Context(conn, actor='cli', data_dir=data),
                    ConfirmPurge({'ids': [item['id'] for item in result.value['removed']]}))
        except (OSError, ValueError, sqlite3.Error, DomainError) as exc:
            parser.error(str(exc))
        print(json.dumps({**result.value, 'files': removed, 'confirmed': confirmed.value['confirmed']}, ensure_ascii=False, indent=2))
    elif args.command == 'migrate':
        try:
            result = migrate(Path(args.data) / 'inventory.sqlite3', dry_run=args.dry_run, legacy=args.legacy)
        except (OSError, ValueError, sqlite3.Error) as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result['validation_error'] or (result['rehearsal'] is not None and not result['rehearsal']['success']):
            return 1
    elif args.command == 'remove-projects':
        from inventory.migrations.remove_projects import migrate as remove_projects
        print(json.dumps(remove_projects(args.data, dry_run=args.dry_run), ensure_ascii=False, indent=2))
    elif args.command == 'import-obsidian':
        print(json.dumps(import_from_directory(args.data, args.source, apply=args.apply), ensure_ascii=False))
    elif args.command == 'timeline':
        from inventory.activity import render_timeline
        try:
            print(render_timeline(args.data, recording_id=args.recording, since=args.since), end='')
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    elif args.command == 'preview-attribute-types':
        from inventory.items.attributes import preview_attribute_types
        database = Path(args.data) / 'inventory.sqlite3'
        try:
            with closing(connect(database, readonly=True)) as conn:
                result = preview_attribute_types(conn)
        except (OSError, sqlite3.Error) as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == 'backup':
        print(backup(args.data, args.target))
    elif args.command == 'normalize-categories':
        if args.apply and not args.data:
            parser.error('--apply 必须显式指定 --data，不能使用默认目录或 INVENTORY_DATA')
        data = args.data or os.environ.get('INVENTORY_DATA', 'data')
        try:
            result = normalize_categories(data, args.apply, args.confirmed)
        except (OSError, ValueError, sqlite3.Error) as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result['failed'] or result['aborted']:
            return 1
    else:
        print(restore(args.archive, args.target))
    return 0


if __name__ == '__main__':
    sys.exit(main())
