"""Copy purchase evidence into the data directory so backups can move it."""
from pathlib import Path
import json
import os
import re
from urllib.parse import urlsplit, urlunsplit

from inventory.errors import DomainError

EVIDENCE_DIR = 'purchase-evidence'
PRIVACY_SKIP = '跳过（隐私）'
_IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.heic', '.avif'}
_TEXT_SUFFIXES = {'.txt', '.md'}
_SCALAR_KEYS = {
    'platform': 'platform', 'platform_name': 'platform',
    'order_number': 'order_number', 'ordernumber': 'order_number',
    'shop': 'shop', 'shop_name': 'shop', 'merchant': 'shop', 'merchant_label': 'shop',
    'ordered_at': 'ordered_at', 'placed_at': 'ordered_at',
    'paid_at': 'paid_at', 'completed_at': 'completed_at', 'finished_at': 'completed_at',
    'status': 'status', 'order_status': 'status',
}
_URL_KEYS = {'url', 'detail_url', 'source_url', 'href'}
_ITEM_LISTS = {'products', 'items', 'lines'}
_PAYMENT_OBJECTS = {'payment', 'money', 'amounts'}
_AMOUNT_KEYS = {
    'goods_total', 'fees', 'discount_total', 'stored_value_payment', 'cash_remainder',
    'order_payment_total', 'page_total', 'page_total_label', 'page_reduction', 'currency',
    'status', 'formula',
}
_MONEY_LABEL = re.compile(r'^(商品总价|订单金额|优惠券|优惠|促销立减|实付款|实付|运费|E卡|京东E卡|礼品卡|礼品卡和领货码|现金)$')
_ORDER_LINE = re.compile(r'订单(?:号|编号)\s*[:：]?\s*([A-Za-z0-9_-]+)')
_SHOP_LINE = re.compile(r'店铺\s*[:：]\s*(\S.{0,149})')
_TIME_LINE = re.compile(r'(下单时间|付款时间|完成时间|成交时间)\s*[:：]\s*(\S.{0,39})')
_STATUS_LINE = re.compile(r'(?:订单)?状态\s*[:：]\s*(\S.{0,39})')
_ITEM_LINE = re.compile(r'(?:商品名称|商品)\s*[:：]\s*(\S.{0,299})')
_MONEY_LINE = re.compile(r'(商品总价|订单金额|优惠券|优惠|实付款|实付|E卡|礼品卡)\s*[:：]?\s*[¥￥]?\s*(\d+(?:\.\d+)?)')
_MARKER_LINE = re.compile(r'^(赠品|退款|已退款|退款成功)$')
_URL_LINE = re.compile(r'https?://\S+')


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


def _public_url(value):
    if not isinstance(value, str):
        return None
    parts = urlsplit(value.strip())
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        return None
    return urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))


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


def _product(row):
    if not isinstance(row, dict):
        return None
    item = {}
    name = _clip(row.get('name') or row.get('title'), 300)
    sku = _clip(row.get('sku') or row.get('商品编号'), 150)
    variant = _clip(row.get('variant') or row.get('selected_variant') or row.get('spec'), 300)
    quantity = row.get('quantity')
    if name:
        item['name'] = name
    if sku:
        item['sku'] = sku
    if variant:
        item['variant'] = variant
    if isinstance(quantity, (str, int)) and not isinstance(quantity, bool) and str(quantity).strip():
        item['quantity'] = str(quantity).strip()[:40]
    unit_price = _clip(row.get('unit_price') if row.get('unit_price') is not None else row.get('price'), 40)
    amount = _clip(row.get('amount'), 40)
    if unit_price:
        item['unit_price'] = unit_price
    if amount:
        item['amount'] = amount
    return item or None


def _amounts(row):
    if not isinstance(row, dict):
        return None
    kept = {}
    for key, value in row.items():
        if key in _AMOUNT_KEYS:
            clipped = _clip(value, 80)
            if clipped:
                kept[key] = clipped
        elif key == 'rows' and isinstance(value, list):
            rows = []
            for entry in value:
                if not isinstance(entry, dict):
                    continue
                label = re.sub(r'\s+', '', _clip(entry.get('label'), 40) or '')
                amount = _clip(entry.get('amount') if entry.get('amount') is not None else entry.get('value'), 40)
                if label and amount and _MONEY_LABEL.match(label):
                    rows.append({'label': label, 'amount': amount})
            if rows:
                kept['rows'] = rows
    return kept or None


def _merge_text(fields, text):
    extracted = derive_from_text(text)
    for key, value in extracted.items():
        if key == 'kind':
            continue
        if key == 'items':
            fields.setdefault('items', [])
            known = {row.get('name') for row in fields['items']}
            for row in value:
                if row.get('name') not in known:
                    fields['items'].append(row)
            continue
        if key == 'amounts':
            target = fields.setdefault('amounts', {})
            for name, amount in value.items():
                target.setdefault(name, amount)
            continue
        fields.setdefault(key, value)


def derive_from_text(text):
    """Pull labeled purchase facts out of page text. Unlabeled lines are discarded."""
    fields = {'kind': 'purchase-evidence'}
    items, amounts, markers = [], {}, []
    times = {'下单时间': 'ordered_at', '付款时间': 'paid_at', '完成时间': 'completed_at', '成交时间': 'completed_at'}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if match := _ORDER_LINE.search(line):
            fields.setdefault('order_number', match.group(1))
        elif match := _SHOP_LINE.search(line):
            fields.setdefault('shop', match.group(1).strip())
        elif match := _TIME_LINE.search(line):
            fields.setdefault(times[match.group(1)], match.group(2).strip())
        elif match := _STATUS_LINE.search(line):
            fields.setdefault('status', match.group(1).strip())
        elif match := _ITEM_LINE.search(line):
            items.append({'name': match.group(1).strip()})
        elif match := _MONEY_LINE.search(line):
            amounts.setdefault(match.group(1), match.group(2))
        elif _MARKER_LINE.match(line):
            markers.append(line)
        elif match := _URL_LINE.search(line):
            url = _public_url(match.group(0).rstrip(').,，。'))
            if url:
                fields.setdefault('source_url', url)
    if items:
        fields['items'] = items
    if amounts:
        fields['amounts'] = amounts
    if markers:
        fields['markers'] = markers
    return fields


def derive_document(value):
    """Keep only purchase facts. Page text, addresses and unknown keys are not copied."""
    fields = {'kind': 'purchase-evidence'}
    if isinstance(value, list):
        items = [item for row in value if (item := _product(row))]
        if items:
            fields['items'] = items
        return fields
    if not isinstance(value, dict):
        return fields
    for key, child in value.items():
        name = key.lower() if isinstance(key, str) else ''
        if name in _SCALAR_KEYS:
            clipped = _clip(child, 300)
            if clipped:
                fields.setdefault(_SCALAR_KEYS[name], clipped)
        elif name in _URL_KEYS:
            url = _public_url(child)
            if url:
                fields.setdefault('source_url', url)
        elif name in _ITEM_LISTS and isinstance(child, list):
            items = [item for row in child if (item := _product(row))]
            if items:
                fields.setdefault('items', []).extend(items)
        elif name in _PAYMENT_OBJECTS:
            amounts = _amounts(child)
            if amounts:
                fields.setdefault('amounts', {}).update(amounts)
        elif name in ('gift', 'is_gift', 'refund', 'refunded') and child:
            fields.setdefault('markers', []).append(name)
        elif name in ('text', 'innertext') and isinstance(child, str):
            _merge_text(fields, child)
        elif name == 'acquisition' and isinstance(child, dict):
            kind = _clip(child.get('kind'), 80)
            if kind:
                fields.setdefault('markers', []).append(kind)
    return fields


def project_evidence(source):
    """Return derived bytes, or a privacy-skip reason when the file cannot be projected."""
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
        body = json.dumps(derive_document(parsed), ensure_ascii=False, sort_keys=True).encode('utf-8')
        return body, None
    if suffix in _TEXT_SUFFIXES:
        try:
            text = source.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            return None, PRIVACY_SKIP
        body = json.dumps(derive_from_text(text), ensure_ascii=False, sort_keys=True).encode('utf-8')
        return body, None
    return None, PRIVACY_SKIP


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
                    payload, reason = project_evidence(source)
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
