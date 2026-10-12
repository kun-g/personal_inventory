"""Local CLI adapter for purchase references. Never starts the app or a model."""
from contextlib import closing
import json
from pathlib import Path

from inventory.context import Context
from inventory.db import connect, migrate
from inventory.operations import apply
from inventory.purchases.service import (ImportReferences, CorrectReference, preview_import,
                                         match_references, get_reference, reference_stats)


def read_json(path):
    path = Path(path)
    if path.stat().st_size > 30_000_000:
        raise ValueError('购买资料文件超过 30 MB')
    return json.loads(path.read_text(encoding='utf-8'))


def import_report(data, source, evidence_root, *, commit=False):
    report = read_json(source)
    database = Path(data).resolve() / 'inventory.sqlite3'
    root = str(Path(evidence_root).resolve())
    if not Path(root).is_dir():
        raise ValueError('证据根目录不存在')
    if commit:
        preview_import(None, report, evidence_root=root)  # Validate before creating or migrating storage.
        # Migration owns its pre-upgrade backup; this adapter only creates or
        # imports into an explicitly selected data directory.
        migrate(database)
        with closing(connect(database)) as conn:
            return apply(Context(conn, actor='cli', data_dir=Path(data).resolve()), ImportReferences({
                'report': report, 'evidence_root': root})).value
    data_dir = Path(data).resolve()
    if not database.exists():
        return preview_import(None, report, evidence_root=root)
    with closing(connect(database, readonly=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='purchase_orders'").fetchone():
            return dict(preview_import(None, report, evidence_root=root), migration_required=True)
        return preview_import(conn, report, evidence_root=root, data_dir=data_dir)


def configure(sub):
    imp = sub.add_parser('purchase-import', help='预览或导入结构化购买参考资料；不创建库存')
    imp.add_argument('source', help='schema_version=2 的 report.json')
    imp.add_argument('--evidence-root', required=True, help='原始证据根目录；存在的文件会复制进数据目录的 purchase-evidence/')
    imp.add_argument('--data', required=True)
    imp.add_argument('--apply', action='store_true')
    query = sub.add_parser('purchase-match', help='用实物线索查询购买参考候选')
    query.add_argument('--data', required=True)
    for key in ('query', 'name', 'brand', 'model', 'sku', 'platform', 'selected-variant'):
        query.add_argument('--' + key)
    query.add_argument('--properties', help='JSON 规格对象，如 {"容量":"256GB"}')
    query.add_argument('--limit', type=int, default=5)
    show = sub.add_parser('purchase-show', help='查询单条购买资料及字段来源')
    show.add_argument('id')
    show.add_argument('--data', required=True)
    stats = sub.add_parser('purchase-stats', help='购买参考资料库数量')
    stats.add_argument('--data', required=True)
    correct = sub.add_parser('purchase-correct', help='保存已核对的购买资料修正；不改原始记录或库存')
    correct.add_argument('id')
    correct.add_argument('--data', required=True)
    correct.add_argument('--version', type=int, required=True)
    correct.add_argument('--changes', required=True, help='修正字段 JSON 文件；字段值为 null 时恢复来源值')
    correct.add_argument('--reason', required=True)
    correct.add_argument('--operation-id', required=True, help='UUID；重试沿用相同编号')


def run(args):
    if args.command == 'purchase-import':
        return import_report(args.data, args.source, args.evidence_root, commit=args.apply)
    database = Path(args.data) / 'inventory.sqlite3'
    if not database.exists():
        raise ValueError('购买参考数据库不存在，请先显式导入资料')
    # Opening a query never migrates, recovers jobs or starts workers.
    with closing(connect(database, readonly=args.command != 'purchase-correct')) as conn:
        if args.command == 'purchase-stats':
            return reference_stats(conn)
        if args.command == 'purchase-show':
            return get_reference(conn, args.id)
        if args.command == 'purchase-correct':
            return apply(Context(conn, actor='cli'), CorrectReference({'id': args.id,
                'version': args.version, 'changes': read_json(args.changes), 'reason': args.reason,
                'operation_id': args.operation_id})).value
        clues = {k: getattr(args, k) for k in ('query', 'name', 'brand', 'model', 'sku', 'platform', 'selected_variant')
                 if getattr(args, k) is not None}
        if args.properties:
            clues['properties'] = json.loads(args.properties)
        return match_references(conn, clues, limit=args.limit)
