"""Validate platform-neutral report v2; retain only reference fields, no raw pages."""
from copy import deepcopy
import json
import re
from urllib.parse import urlsplit

from inventory.errors import DomainError


def invalid(message):
    raise DomainError('invalid', message)


def text(value, *, required=False, limit=10000):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        invalid('购买资料文本字段无效或过长')
    return value


def pick(value, keys):
    if value is None:
        return {}
    if not isinstance(value, dict):
        invalid('购买资料字段必须是对象')
    return {k: deepcopy(value[k]) for k in keys if k in value}


def evidence(value):
    if value is None:
        return None
    if isinstance(value, str):
        return {'detail': text(value)}
    if not isinstance(value, dict):
        invalid('证据必须是对象')
    out = pick(value, ('file', 'type', 'label', 'quote', 'detail', 'crop', 'sha256',
                       'image_width', 'image_height', 'low_resolution'))
    if out.get('file'):
        path = text(out['file'], limit=2000)
        if path.startswith(('/', '\\')) or '..' in path.replace('\\', '/').split('/'):
            invalid('证据文件必须是采集目录内的相对路径')
    return out


def string_map(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 200:
        invalid('商品属性必须是有限的键值对象')
    return {text(k, required=True, limit=150): text(v, limit=3000)
            for k, v in value.items() if v is not None}


def normalize_report(report, evidence_root):
    if not isinstance(report, dict) or report.get('schema_version') != 2:
        invalid('需要 schema_version=2 的购买资料 report.json')
    text(evidence_root, required=True, limit=2000)
    orders, lines = report.get('source_orders'), report.get('items')
    if not isinstance(orders, list) or not isinstance(lines, list) or max(len(orders), len(lines)) > 20000:
        invalid('购买资料订单或商品列表无效')
    excluded = {}
    for row in report.get('excluded_records', []):
        if not isinstance(row, dict):
            invalid('非实物记录无效')
        excluded[row.get('source_order_id')] = pick(row, ('kind', 'reason', 'related_source_order_id'))
    sources, products = {}, {}
    original_sources = {}
    for raw in orders:
        if not isinstance(raw, dict):
            invalid('订单必须是对象')
        platform = text(raw.get('platform'), required=True, limit=40)
        number = text(raw.get('order_number'), required=True, limit=100)
        if not re.fullmatch(r'[a-z0-9_-]+', platform) or ':' in number:
            invalid('平台或订单编号无效')
        key = platform + ':' + number
        if raw.get('id') != key or key in sources:
            invalid('订单标识不一致或重复')
        row = {k: text(raw.get(k)) for k in ('platform_name', 'ordered_at', 'paid_at', 'status',
                 'shop', 'shop_evidence', 'title', 'capture_status')}
        row.update(id=key, platform=platform, order_number=number,
                   reviewed=raw.get('reviewed') is True, evidence_root=evidence_root,
                   evidence_files=[evidence({'file': p})['file'] for p in raw.get('evidence_files', [])],
                   money=pick(raw.get('money'), ('currency', 'page_total', 'page_total_label', 'page_reduction')),
                   payment=pick(raw.get('payment'), ('status', 'goods_total', 'fees', 'discount_total',
                       'stored_value_payment', 'cash_remainder', 'order_payment_total', 'cash_method', 'formula')),
                   excluded=excluded.get(key))
        sources[key] = row
        original_sources[key] = raw
    if set(excluded) - set(sources):
        invalid('非实物记录引用了不存在的订单')
    for raw in lines:
        if not isinstance(raw, dict):
            invalid('商品条目必须是对象')
        key = text(raw.get('id'), required=True, limit=300)
        parent = raw.get('source_order_id')
        if parent not in sources or not key.startswith(parent + ':') or key in products:
            invalid('商品标识重复或来源订单不一致')
        row = {k: text(raw.get(k)) for k in ('name', 'raw_title', 'brand', 'model', 'category', 'selected_variant')}
        fields = raw.get('field_evidence') or {}
        if not isinstance(fields, dict):
            invalid('字段证据必须是对象')
        row.update(id=key, source_order_id=parent, properties=string_map(raw.get('properties')),
                   reviewed=raw.get('reviewed') is True,
                   field_evidence={k: evidence(v) for k, v in fields.items()
                                   if k in ('name', 'brand', 'model', 'brand/model', 'category', 'selected_variant', 'properties')},
                   evidence=[evidence(v) for v in raw.get('evidence', [])], preview=evidence(raw.get('preview')),
                   acquisition=pick(raw.get('acquisition'), ('kind', 'parent_item_id', 'group_id', 'basis')),
                   quantity=pick(raw.get('quantity'), ('ordered', 'unit')),
                   package_contents=deepcopy(raw.get('package_contents') or []),
                   allocated_cost=raw.get('allocated_cost'), cost_basis=raw.get('cost_basis'))
        row['sku'] = row['properties'].get('商品编号')
        # Manually reviewed single-line reports may store SKU only on the source.
        source_raw = original_sources[parent]
        source_products = source_raw.get('products') or []
        if not row['sku'] and len(source_products) == 1:
            row['sku'] = source_products[0].get('sku')
            if not row['sku']:
                url = urlsplit(source_products[0].get('product_url') or '')
                match = re.fullmatch(r'/(\d+)\.html', url.path)
                if url.hostname == 'item.jd.com' and match:
                    row['sku'] = match[1]
        row['sku'] = text(str(row['sku']) if row['sku'] is not None else None, limit=150)
        products[key] = row
    # The normalized documents never contain recipient fields, raw DOM, or URLs
    # with cookies/tokens. Full evidence remains in the explicitly named private root.
    return {'orders': list(sources.values()), 'lines': list(products.values())}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
