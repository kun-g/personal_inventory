"""Copy purchase evidence into the data directory so backups can move it."""
from pathlib import Path
import json
import os

from inventory.errors import DomainError

EVIDENCE_DIR = 'purchase-evidence'
PRIVACY_SKIP = '跳过（隐私）'
_IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.heic', '.avif'}
_TEXT_SUFFIXES = {'.txt', '.md'}
_ORDER_KEYS = ('platform', 'platform_name', 'order_number', 'shop', 'ordered_at', 'paid_at', 'status')
_AMOUNT_KEYS = {
    'goods_total', 'fees', 'discount_total', 'stored_value_payment', 'cash_remainder',
    'order_payment_total', 'page_total', 'page_total_label', 'page_reduction', 'currency',
    'status', 'formula', 'cash_method',
}


def _relative(value):
    if not isinstance(value, str) or not value or value.startswith(f'{EVIDENCE_DIR}/'):
        return None
    return value.replace('\\', '/')


def _files(document, kind):
    found = []
    if kind == 'orders':
        found.extend(name for name in document.get('evidence_files') or [] if _relative(name))
    else:
        for entry in document.get('evidence') or []:
            if isinstance(entry, dict) and _relative(entry.get('file')):
                found.append(entry['file'])
        preview = document.get('preview')
        if isinstance(preview, dict) and _relative(preview.get('file')):
            found.append(preview['file'])
        fields = document.get('field_evidence') or {}
        if isinstance(fields, dict):
            for entry in fields.values():
                if isinstance(entry, dict) and _relative(entry.get('file')):
                    found.append(entry['file'])
    return found


def _clip(value, limit):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    return value[:limit]


def _remember(bucket, value):
    clipped = _clip(value, 80)
    if clipped and clipped not in bucket:
        bucket.append(clipped)


def derive_from_records(orders, lines):
    """Project stored order and line fields. Page text is not an input."""
    fields = {'kind': 'purchase-evidence'}
    amounts, markers = {}, []
    for order in orders:
        for key in _ORDER_KEYS:
            clipped = _clip(order.get(key), 300)
            if clipped:
                fields.setdefault(key, clipped)
        for source in (order.get('money'), order.get('payment')):
            if not isinstance(source, dict):
                continue
            for key, value in source.items():
                if key in _AMOUNT_KEYS:
                    clipped = _clip(value, 80)
                    if clipped:
                        amounts.setdefault(key, clipped)
        excluded = order.get('excluded')
        if isinstance(excluded, dict):
            _remember(markers, excluded.get('kind'))
    items = []
    for line in lines:
        item = {}
        name = _clip(line.get('name'), 300)
        sku = _clip(line.get('sku'), 150)
        variant = _clip(line.get('selected_variant'), 300)
        quantity = line.get('quantity') if isinstance(line.get('quantity'), dict) else {}
        ordered = quantity.get('ordered')
        if name:
            item['name'] = name
        if sku:
            item['sku'] = sku
        if variant:
            item['variant'] = variant
        if isinstance(ordered, (str, int)) and not isinstance(ordered, bool) and str(ordered).strip():
            item['quantity'] = str(ordered).strip()[:40]
        acquisition = line.get('acquisition')
        if isinstance(acquisition, dict) and acquisition.get('kind') not in (None, 'purchase'):
            _remember(markers, acquisition.get('kind'))
        if item:
            items.append(item)
    if amounts:
        fields['amounts'] = amounts
    if items:
        fields['items'] = items
    if markers:
        fields['markers'] = markers
    return fields


def _records_for(bundle, relative):
    """Orders and lines whose normalized fields may be written for this evidence path."""
    orders_by_id = {row['id']: row for row in bundle['orders']}
    lines_by_order = {}
    for line in bundle['lines']:
        lines_by_order.setdefault(line.get('source_order_id'), []).append(line)
    orders, lines = [], []
    seen_orders, seen_lines = set(), set()

    def add_line(line):
        if line['id'] in seen_lines:
            return
        seen_lines.add(line['id'])
        lines.append(line)

    def add_order(order, *, with_lines):
        if order['id'] not in seen_orders:
            seen_orders.add(order['id'])
            orders.append(order)
        if with_lines:
            for line in lines_by_order.get(order['id'], []):
                add_line(line)

    for order in bundle['orders']:
        if relative in _files(order, 'orders'):
            add_order(order, with_lines=True)
    for line in bundle['lines']:
        if relative in _files(line, 'lines'):
            parent = orders_by_id.get(line.get('source_order_id'))
            if parent is not None:
                add_order(parent, with_lines=False)
            add_line(line)
    return orders, lines


def project_evidence(source, orders, lines):
    """Return derived bytes, or a privacy-skip reason when the file cannot be projected.

    JSON and text are recognized only so invalid files can be skipped. Their contents,
    including innerText, are discarded. The stored document comes from normalized records.
    """
    suffix = source.suffix.lower()
    if suffix in _IMAGE_SUFFIXES:
        return source.read_bytes(), None
    if suffix == '.json':
        try:
            parsed = json.loads(source.read_text(encoding='utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, PRIVACY_SKIP
        if not isinstance(parsed, (dict, list)):
            return None, PRIVACY_SKIP
    elif suffix in _TEXT_SUFFIXES:
        try:
            source.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            return None, PRIVACY_SKIP
    else:
        return None, PRIVACY_SKIP
    body = json.dumps(derive_from_records(orders, lines), ensure_ascii=False, sort_keys=True).encode('utf-8')
    return body, None


def _inside(data_dir, path):
    try:
        return path.resolve().is_relative_to(data_dir.resolve())
    except OSError:
        return False


def _assert_copy_target(data_dir, target):
    evidence_dir = data_dir / EVIDENCE_DIR
    if evidence_dir.is_symlink() and not _inside(data_dir, evidence_dir):
        raise DomainError('invalid', '购买证据目录不能指向数据目录之外')
    if not _inside(data_dir, target if target.exists() or target.is_symlink() else target.parent / target.name):
        raise DomainError('invalid', '购买证据不能写到数据目录之外')


def _stored_inside(data_dir, relative):
    path = data_dir / EVIDENCE_DIR / relative
    return path.is_file() and not path.is_symlink() and _inside(data_dir, path)


def _clear_file(entry, missing, privacy):
    name = _relative(entry.get('file'))
    if name in privacy:
        entry.pop('file', None)
        entry['missing'] = True
        entry['missing_reason'] = PRIVACY_SKIP
    elif name in missing:
        entry.pop('file', None)
        entry['missing'] = True


def _rewrite(document, kind, mapping, missing, privacy):
    def placed(name):
        key = name.replace('\\', '/') if isinstance(name, str) else name
        if key in mapping:
            return mapping[key]
        if isinstance(key, str) and key.startswith(f'{EVIDENCE_DIR}/'):
            return key
        return None

    if kind == 'orders':
        document['evidence_files'] = [stored for name in document.get('evidence_files') or []
                                      if (stored := placed(name))]
    else:
        for entry in document.get('evidence') or []:
            if isinstance(entry, dict) and isinstance(entry.get('file'), str):
                stored = placed(entry['file'])
                if stored:
                    entry['file'] = stored
                else:
                    _clear_file(entry, missing, privacy)
        preview = document.get('preview')
        if isinstance(preview, dict) and isinstance(preview.get('file'), str):
            stored = placed(preview['file'])
            if stored:
                preview['file'] = stored
            else:
                _clear_file(preview, missing, privacy)
        for entry in (document.get('field_evidence') or {}).values():
            if isinstance(entry, dict) and isinstance(entry.get('file'), str):
                stored = placed(entry['file'])
                if stored:
                    entry['file'] = stored
                else:
                    _clear_file(entry, missing, privacy)
    if kind == 'orders' and (mapping or document.get('evidence_files')):
        document['evidence_root'] = EVIDENCE_DIR
    if missing:
        document['evidence_missing'] = missing
    if privacy:
        document['evidence_skipped'] = [{'file': name, 'reason': PRIVACY_SKIP} for name in privacy]


def relocate_bundle(data_dir, evidence_root, bundle, *, copy):
    """Map files into purchase-evidence/. Text becomes a whitelist document; unknown files are not copied."""
    root = Path(evidence_root).resolve()
    data_dir = Path(data_dir).resolve()
    if copy:
        evidence_dir = data_dir / EVIDENCE_DIR
        if evidence_dir.is_symlink() and not _inside(data_dir, evidence_dir):
            raise DomainError('invalid', '购买证据目录不能指向数据目录之外')
    missing, privacy = [], []
    for kind, rows in (('orders', bundle['orders']), ('lines', bundle['lines'])):
        for document in rows:
            mapping, absent, hidden = {}, [], []
            for relative in _files(document, kind):
                source = (root / relative).resolve()
                stored = f'{EVIDENCE_DIR}/{relative}'
                source_ok = source.is_file() and source.is_relative_to(root)
                if source_ok:
                    payload, reason = project_evidence(source, *_records_for(bundle, relative))
                    if reason:
                        hidden.append(relative)
                        privacy.append(relative)
                        continue
                    if copy:
                        target = data_dir / stored
                        _assert_copy_target(data_dir, target)
                        target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                        if not target.is_file() or target.read_bytes() != payload:
                            temporary = target.with_name(target.name + '.tmp')
                            temporary.write_bytes(payload)
                            os.chmod(temporary, 0o600)
                            temporary.replace(target)
                    mapping[relative] = stored
                elif _stored_inside(data_dir, relative):
                    mapping[relative] = stored
                else:
                    absent.append(relative)
                    missing.append(relative)
            _rewrite(document, kind, mapping, absent, hidden)
    skipped = [{'file': name, 'reason': PRIVACY_SKIP} for name in dict.fromkeys(privacy)]
    return missing, skipped


def stored_evidence_paths(conn):
    """Registered evidence file fields only. Free text is not a file reference."""
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    found = set()

    def add(value):
        if isinstance(value, str) and value.startswith(f'{EVIDENCE_DIR}/') and '..' not in Path(value).parts:
            found.add(value)

    def collect(document, kind):
        if kind == 'orders':
            for name in document.get('evidence_files') or []:
                add(name)
            return
        for entry in document.get('evidence') or []:
            if isinstance(entry, dict):
                add(entry.get('file'))
        preview = document.get('preview')
        if isinstance(preview, dict):
            add(preview.get('file'))
        fields = document.get('field_evidence') or {}
        if isinstance(fields, dict):
            for entry in fields.values():
                if isinstance(entry, dict):
                    add(entry.get('file'))

    if 'purchase_orders' in names:
        for (raw,) in conn.execute('SELECT document FROM purchase_orders'):
            collect(json.loads(raw), 'orders')
    if 'purchase_lines' in names:
        for (raw,) in conn.execute('SELECT document FROM purchase_lines'):
            collect(json.loads(raw), 'lines')
    return sorted(found)
