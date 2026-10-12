"""Deterministic candidate retrieval; scores rank evidence, never assert ownership."""
import re
import unicodedata

from categories import category_values, suggest_category
from inventory.errors import DomainError
from .normalize import string_map, text

ALIASES = {'color': '颜色', 'colour': '颜色', 'capacity': '容量', 'size': '尺寸',
           'length': '长度', 'version': '版本'}
EXCLUSION_SERVICE = '服务或权益记录，不作为实物身份候选'
EXCLUSION_REFUND = '已取消或退款的订单，不作为实际购得的依据'
SERVICE = re.compile(r'^(?:运费险|退货运费险|PLUS.*年卡.*|.*AppleCare\+.*|购药开方服务|京东.*(?:安装[（(].*|电池保|延保.*|只换不修.*)|'
                     r'.*(?:主治医师|主任医师).*(?:医院|卫生院))$', re.I)
# Imported "model" fields sometimes contain only a product type or production
# method. These are not model identifiers and must not supply identity evidence.
GENERIC_MODELS = {'鼠标', '键盘', '耳机', '手机', '平板', '电脑', '内裤', '袜子', '鞋子',
                  '短袖', '长袖', '长裤', '上衣', '裤子', '打印机', '3d打印'}
COMPATIBILITY = re.compile(r'适用于?|兼容')
DEVICE_ACCESSORIES = re.compile(r'保护壳|保护套|键盘膜|保护膜|钢化膜|防尘罩|支架|转接头|数据线|充电线')


def folded(value):
    return unicodedata.normalize('NFKC', value or '').casefold()


def identity(value):
    return re.sub(r'[^a-z0-9\u3400-\u9fff]', '', folded(value))


def brands(value):
    return {identity(p) for p in re.split(r'[/()（）,，]', value or '') if identity(p)}


def literal_model(model, title):
    # Preserve token boundaries: model 50503 must not match 505030 or 50503A.
    return bool(model and re.search(r'(?<![a-z0-9])' + re.escape(folded(model)) + r'(?![a-z0-9])', folded(title)))


def useful_model(value):
    return bool(value and folded(value).strip() not in GENERIC_MODELS)


def identity_text(ref):
    # raw_title can describe every line in an order, including a sibling product.
    # Never use it as extra evidence when the individual line has a name.
    return ' '.join(COMPATIBILITY.split(str(value or ''), maxsplit=1)[0]
                    for value in (ref.get('name') or ref.get('raw_title'), ref.get('brand'),
                                  ref.get('model'), ref.get('selected_variant')))


def link_block_reason(ref):
    """Refunds and non-physical orders stay visible but are not purchase links."""
    source = ref.get('source') or {}
    if source.get('excluded') or SERVICE.fullmatch(ref.get('name') or ''):
        return EXCLUSION_SERVICE
    if re.search(r'已取消|已退款|退款成功|交易关闭', source.get('status') or ''):
        return EXCLUSION_REFUND
    return None


def accessory_conflict(clues, ref):
    observed = ' '.join(clues.get(k) or '' for k in ('name', 'query', 'model'))
    title = ref.get('name') or ''
    if re.search(r'iphone|ipad|macbook', observed, re.I):
        if not DEVICE_ACCESSORIES.search(observed) and DEVICE_ACCESSORIES.search(title):
            return '设备配件不能作为设备本体的身份候选'
    if re.search(r'烘干机|干衣机|洗衣机', observed):
        parts = re.compile(r'排水管|分水器|下水.*接头|地漏')
        if not parts.search(observed) and parts.search(title):
            return '排水配件不能作为家电本体的身份候选'
    return None


def specs(properties, variant=''):
    result = {ALIASES.get(k, k): str(v) for k, v in properties.items()}
    capacities = re.findall(r'(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*(tb|gb)(?![a-z])', folded(variant))
    if len(capacities) == 1:
        result['容量'] = ''.join(capacities[0])
    colors = set(re.findall(r'天蓝色|深蓝色|浅蓝色|深灰色|浅灰色|黑色|白色|蓝色|红色|绿色|黄色|紫色|银色|金色|灰色|粉色', variant))
    if len(colors) == 1:
        result['颜色'] = next(iter(colors))
    lengths = re.findall(r'(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*(厘米|cm|米|m)(?![a-z0-9])', folded(variant))
    if len(lengths) == 1:
        result['长度'] = ''.join(lengths[0])
    return result


def spec_key(key, value):
    value = folded(value).replace(' ', '')
    match = re.fullmatch(r'(\d+(?:\.\d+)?)(tb|gb|厘米|cm|米|m)', value)
    if match:
        number, unit = match.groups()
        if key == '容量' and unit in ('gb', 'tb'):
            return str(float(number) * (1024 if unit == 'tb' else 1)) + 'gb'
        if key == '长度' and unit in ('厘米', 'cm', '米', 'm'):
            return str(float(number) * (100 if unit in ('米', 'm') else 1)) + 'cm'
    return identity(value)


def provenance(ref, field, *, imported=False):
    if field in ref['corrections'] and not imported:
        return {'kind': 'reference_correction', **ref['corrections'][field]}
    detail = ref['field_evidence'].get(field) or (ref['field_evidence'].get('brand/model') if field in ('brand', 'model') else None)
    if not detail and field == 'properties':
        detail = next((v for v in ref['field_evidence'].values()
                       if v and '/products/' in v.get('file', '')), None)
    file = (detail or {}).get('file', '')
    kind = 'current_product_page' if '/products/' in file else 'reviewed_reference' if ref['reviewed'] else 'order_record'
    return {'kind': kind, 'evidence': detail or ref['evidence'], 'evidence_root': ref['source']['evidence_root']}


def _candidate(ref, clues):
    if clues.get('platform') and clues['platform'] != ref['source']['platform']:
        return None
    reasons, conflicts, unknown = [], [], []
    score = 0
    strong = False
    haystack = identity_text(ref)
    if clues.get('sku') and clues.get('platform') == ref['source']['platform']:
        if clues['sku'] == ref['sku']:
            reasons.append('同一平台 SKU 完全相同'); score += 100; strong = True
        elif ref['sku']:
            conflicts.append({'field': 'sku', 'observed': clues['sku'], 'reference': ref['sku']})
    if clues.get('model'):
        if not useful_model(clues['model']):
            unknown.append('model')
        elif useful_model(ref['model']):
            if identity(clues['model']) == identity(ref['model']):
                reasons.append('完整型号相同'); score += 70
            elif (not re.search(r'\d', ref['model']) and
                  folded(clues['model']).startswith(folded(ref['model']) + ' ')):
                # A family such as "MacBook Air" does not contradict a fuller
                # inventory model, but also cannot verify generation or variant.
                unknown.append('model')
            else:
                conflicts.append({'field': 'model', 'observed': clues['model'], 'reference': ref['model']})
        elif literal_model(clues['model'], haystack):
            reasons.append('订单商品文字包含所见型号（型号字段待补）'); score += 45
        else:
            unknown.append('model')
    if clues.get('brand'):
        if ref['brand']:
            if brands(clues['brand']) & brands(ref['brand']):
                reasons.append('品牌相符'); score += 15
                strong = strong or '完整型号相同' in reasons
            else:
                conflicts.append({'field': 'brand', 'observed': clues['brand'], 'reference': ref['brand']})
        elif any(b in identity(haystack) for b in brands(clues['brand'])):
            reasons.append('商品文字包含品牌线索'); score += 8
        else:
            unknown.append('brand')
    query = clues.get('query') or clues.get('name')
    if query:
        tokens = re.findall(r'[a-z0-9]+(?:[-.][a-z0-9]+)*|[\u3400-\u9fff]+', folded(query))
        hits = [t for t in tokens if (t in folded(haystack) if re.search(r'[\u3400-\u9fff]', t)
                                     else literal_model(t, haystack))]
        # Generation and numeric identifiers are mandatory: Master 3 must not
        # match Master 4 merely because four of five other words overlap.
        identifiers_present = all(t in hits for t in tokens if re.search(r'\d', t))
        if tokens and identifiers_present and len(hits) / len(tokens) >= .8:
            reasons.append('名称关键词相符：' + '、'.join(hits)); score += round(25 * len(hits) / len(tokens))
            if useful_model(ref['model']) and literal_model(ref['model'], query):
                reasons.append('查询文字包含完整型号'); score += 45
    wanted = specs(clues.get('properties', {}), clues.get('selected_variant') or '')
    actual = specs(ref['properties'], ref.get('selected_variant') or '')
    corrected_specs = specs(ref['corrections'].get('properties', {}).get('value', {}))
    actual.update(corrected_specs)
    for key, value in wanted.items():
        if key in actual:
            if spec_key(key, value) == spec_key(key, actual[key]):
                reasons.append(f'{key}相符'); score += 4
            else:
                conflicts.append({'field': key, 'observed': value, 'reference': actual[key]})
        else:
            unknown.append(key)
    # Brand/colour alone are insufficient identity anchors.
    anchor = any(r.startswith(('同一平台', '完整型号', '订单商品文字', '名称关键词')) for r in reasons)
    if not anchor:
        return None
    exclusion = link_block_reason(ref) or accessory_conflict(clues, ref)
    blocked = bool(conflicts or exclusion)
    quality = 'conflicting' if blocked else 'strong' if strong and not unknown else 'possible' if score >= 45 else 'weak'
    suggestions = {}
    if not blocked:
        for field in ('name', 'brand', 'model', 'selected_variant'):
            value = ref.get(field)
            if field == 'model' and not useful_model(value):
                continue
            if value and not clues.get(field):
                suggestions[field] = {'value': value, 'source': provenance(ref, field)}
        # Historical selected options take precedence over the current catalogue.
        # Retain per-property provenance rather than labeling all catalogue values
        # as facts observed in the order or photo.
        property_suggestions = {k: v for k, v in actual.items()
                                if k not in wanted and k != '商品编号'}
        if property_suggestions:
            selected = specs({}, ref.get('selected_variant') or '')
            suggestions['properties'] = {'value': property_suggestions, 'source': {
                'kind': 'per_field', 'fields': {k: (provenance(ref, 'selected_variant')
                    if k in selected and k not in corrected_specs else
                    provenance(ref, 'properties', imported=k not in corrected_specs))
                    for k in property_suggestions}}}
        category = ref.get('category')
        if category in category_values():
            suggestions['category'] = {'value': category, 'source': provenance(ref, 'category')}
        else:
            category, basis, _ = suggest_category(ref.get('name') or '', ref.get('model') or '', '')
            if category in category_values() and category != '其他':
                suggestions['category'] = {'value': category, 'source': {'kind': 'taxonomy_suggestion', 'basis': basis}}
    source = ref['source']
    return {'reference_id': ref['id'], 'source_order_id': ref['source_order_id'], 'name': ref['name'],
            'platform': source['platform'], 'sku': ref['sku'], 'model': ref['model'], 'brand': ref['brand'],
            'selected_variant': ref['selected_variant'], 'ordered_at': source['ordered_at'], 'shop': source['shop'],
            'order_status': source['status'], 'capture_status': source['capture_status'], 'reviewed': ref['reviewed'],
            'acquisition': ref['acquisition'], 'preview': ref['preview'],
            'evidence_root': source['evidence_root'], 'evidence': ref['evidence'],
            'match_quality': quality, 'rank_score': score, 'reasons': reasons, 'conflicts': conflicts,
            'unverified_fields': unknown, 'exclusion_reason': exclusion, 'suggestions': suggestions,
            'requires_confirmation': True}


def match(references, clues, *, limit=5):
    allowed = {'query', 'name', 'brand', 'model', 'sku', 'platform', 'selected_variant', 'properties'}
    if not isinstance(clues, dict) or set(clues) - allowed or type(limit) is not int or not 1 <= limit <= 20:
        raise DomainError('invalid', '查询线索无效，limit 范围为 1..20')
    clues = {k: string_map(v) if k == 'properties' else text(v, limit=1000) for k, v in clues.items()}
    if clues.get('sku') and not clues.get('platform'):
        raise DomainError('invalid', 'SKU 查询必须同时指定平台')
    if not any(clues.get(k) for k in ('query', 'name', 'model', 'sku')):
        raise DomainError('invalid', '请提供名称、型号或平台 SKU 线索')
    candidates, excluded = [], []
    for ref in references:
        candidate = _candidate(ref, clues)
        if candidate:
            (excluded if candidate['exclusion_reason'] else candidates).append(candidate)
    candidates.sort(key=lambda c: (bool(c['conflicts']), -c['rank_score'], c['reference_id']))
    excluded.sort(key=lambda c: (-c['rank_score'], c['reference_id']))
    return {'query': clues, 'candidates': candidates[:limit], 'excluded': excluded[:limit],
            'candidate_count': len(candidates), 'excluded_count': len(excluded),
            'automatic_match': False, 'inventory_modified': False}
