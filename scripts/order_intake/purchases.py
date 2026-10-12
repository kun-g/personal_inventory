"""Platform-neutral purchase facts; source orders are not inventory items.

Adapters supply observations. A private review file supplies checked identities,
line items and relationships. No stock writes and no zero-price inference.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation


def money(value):
    if value is None or value == '':
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('Money must be an explicit numeric field') from exc
    if not number.is_finite() or number < 0:
        raise ValueError('Invalid monetary value')
    return format(number.quantize(Decimal('.01')), 'f')


def normalize_purchases(observations, reviews):
    """Return source orders, physical candidates and separate service records.

    Reviews use namespaced source IDs (e.g. ``jd:123``), with an ``items`` list
    for multi-item orders. Gift parents refer to item IDs, never to a same-title
    heuristic. Missing identity fields remain null. All quantities are ordered
    quantities: ownership must be checked separately.
    """
    sources, items, excluded = [], [], []
    seen = set()
    for observation in observations:
        source = deepcopy(observation)
        source_id = f"{source['platform']}:{source['order_number']}"
        if source_id in seen:
            raise ValueError(f'Duplicate source order: {source_id}')
        seen.add(source_id)
        review = reviews.get(source_id, {})
        source.update(deepcopy(review.get('source', {})))
        # A review cannot change a source identity or its observed money.
        source.update(id=source_id, platform=observation['platform'],
                      order_number=observation['order_number'],
                      money=deepcopy(observation.get('money', {})),
                      payment=deepcopy(observation.get('payment')))
        source['money'] = {
            'currency': source['money'].get('currency', 'CNY'),
            'page_total': money(source['money'].get('page_total')),
            'page_total_label': source['money'].get('page_total_label'),
            'page_reduction': money(source['money'].get('page_reduction')),
        }
        source['reviewed'] = bool(review)
        sources.append(source)
        if review.get('record_kind', source.get('record_kind')) == 'nonphysical':
            excluded.append({
                'source_order_id': source_id,
                'title': source.get('title'),
                'kind': review.get('nonphysical_kind', source.get('nonphysical_kind', 'service_or_entitlement')),
                'reason': review.get('exclusion_reason', source.get('exclusion_reason', '没有新增实物')),
                'related_source_order_id': review.get('related_source_order_id', source.get('related_source_order_id')),
                'basis': deepcopy(review.get('basis', source.get('classification_basis', []))),
            })
            continue
        # Unreviewed observations remain drafts; one visible order card does not
        # prove that an order contains only one product.
        rows = review.get('items', [{'key': 'draft', 'name': source.get('title'),
                                     'notes': ['待核对订单内实物明细和数量']}])
        for row in rows:
            item_id = f"{source_id}:{row['key']}"
            acquisition = deepcopy(row.get('acquisition', {}))
            acquisition.setdefault('kind', 'unknown')
            if acquisition['kind'] not in ('purchase', 'gift_with_purchase', 'gift', 'unknown'):
                raise ValueError('Unsupported acquisition kind')
            if acquisition['kind'].startswith('gift') and not acquisition.get('basis'):
                raise ValueError('A gift needs evidence; a zero total is not evidence')
            if acquisition.get('parent_item_id') and acquisition['kind'] != 'gift_with_purchase':
                raise ValueError('Only a purchase gift may have a parent item')
            quantity = row.get('ordered_quantity')
            if quantity is not None and (isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1):
                raise ValueError('Ordered quantity must be a positive integer')
            cost = row.get('allocated_cost')
            if cost is not None and not row.get('cost_basis'):
                raise ValueError('Allocated cost needs an explicit basis')
            if acquisition['kind'].startswith('gift') and money(cost) == '0.00':
                raise ValueError('Do not convert a gift order total into zero purchase cost')
            items.append({
                'id': item_id, 'source_order_id': source_id,
                'name': row.get('name') or source.get('title'),
                'raw_title': source.get('title'),
                'brand': row.get('brand'), 'model': row.get('model'),
                'category': row.get('category'),
                'selected_variant': row.get('selected_variant', source.get('selected_variant')),
                'properties': deepcopy(row.get('properties', {})),
                'quantity': {'ordered': quantity, 'unit': row.get('unit'), 'on_hand': None},
                'package_contents': deepcopy(row.get('package_contents', [])),
                'acquisition': acquisition,
                'allocated_cost': money(cost), 'cost_basis': row.get('cost_basis'),
                'notes': list(row.get('notes', [])),
                'evidence': deepcopy(row.get('evidence', [])),
                'preview': deepcopy(row.get('preview')),
                'field_evidence': deepcopy(row.get('field_evidence', {})),
                'reviewed': bool(review), 'inventory_imported': False,
            })
    unknown_reviews = set(reviews) - seen
    if unknown_reviews:
        raise ValueError(f'Review refers to absent source orders: {sorted(unknown_reviews)}')
    by_id = {item['id']: item for item in items}
    if len(by_id) != len(items):
        raise ValueError('Duplicate line-item key')
    for item in items:
        chain = {item['id']}
        current = item
        while parent_id := current['acquisition'].get('parent_item_id'):
            if parent_id not in by_id:
                raise ValueError('Gift parent is absent; leave it unresolved instead of guessing')
            if parent_id in chain:
                raise ValueError('Cyclic purchase relationship')
            chain.add(parent_id)
            current = by_id[parent_id]
        item['acquisition']['group_id'] = current['id']
    return {'schema_version': 2, 'inventory_imported': False,
            'coverage': {'all_history_complete': False, 'source_order_count': len(sources)},
            'source_orders': sources, 'items': items, 'excluded_records': excluded}
