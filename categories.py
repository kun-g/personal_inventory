"""Approved taxonomy and conservative, reviewable legacy suggestions."""
import json
from pathlib import Path

TAXONOMY = json.loads(Path(__file__).with_name('taxonomy.json').read_text(encoding='utf-8'))


def category_table():
    """Public labels only; migration keywords are not frontend choices."""
    return [{'name': c['name'], 'children': [s['name'] for s in c['children']]}
            for c in TAXONOMY['categories']]


def category_values():
    return {c['name'] for c in TAXONOMY['categories']} | {
        c['name'] + '/' + s['name'] for c in TAXONOMY['categories'] for s in c['children']}


def prompt_categories():
    # Include every approved child; compact punctuation keeps the prompts short.
    return '；'.join(c['name'] + ('/' + '、'.join(s['name'] for s in c['children'])
                                if c['children'] else '') for c in TAXONOMY['categories'])


def suggest_category(name, model, category):
    """Return (suggestion, basis, needs_confirmation), without consulting a model."""
    groups = {c['name']: c for c in TAXONOMY['categories']}
    leaves = {c['name'] + '/' + s['name'] for c in groups.values() for s in c['children']}
    old = category.strip()
    if old in leaves:
        return old, '已是分类表中的二级分类', False
    mapped = TAXONOMY['legacy_mappings'].get(old, old)
    basis = f'旧值映射：{old or "（空）"} → {mapped}' if mapped != old else '沿用已有一级分类'
    if mapped in leaves:
        return mapped, basis, False
    if mapped in groups and not groups[mapped]['children']:
        return mapped, basis + '；分类表未设二级', False

    # A legacy primary mapping limits inference to its children. Conflicting hits
    # keep the primary instead of guessing which part of a set is the main item.
    scope = [groups[mapped]] if mapped in groups else groups.values()
    words = (name + ' ' + model).casefold()
    matches = {}
    for group in scope:
        for child in group['children']:
            hits = [w for w in child['keywords'] if w.casefold() in words]
            if hits:
                matches[group['name'] + '/' + child['name']] = hits
    if len(matches) == 1:
        target, hits = next(iter(matches.items()))
        return target, f'名称/型号命中：{"、".join(hits)}；需确认', True
    if matches:
        parents = {target.split('/')[0] for target in matches}
        target = mapped if mapped in groups else next(iter(parents)) if len(parents) == 1 else (old or '其他')
        return target, f'名称/型号同时命中：{"、".join(matches)}；保留一级或原值，需确认', True
    target = mapped or '其他'
    return target, '名称/型号不足以确定分类表中的二级；需确认并查看照片，必要时建议新增分类', True


def normalize_model_result(value, notes_field, notes_limit):
    """Normalize a format-validated suggestion without rejecting unknown labels."""
    table = category_table()
    parents = {c['name'] for c in table}
    allowed = category_values()
    original = value['category']
    if original in allowed:
        return value
    label = original.strip().replace('：', '/').replace(':', '/')
    if label in allowed:
        target = label
    else:
        primary = label.partition('/')[0]
        hint = primary if primary in parents else label
        target, _, _ = suggest_category(value['name'], value['model'], hint)
        if target not in allowed:
            target = primary if primary in parents else '其他'
    note = f'模型原分类：{json.dumps(original, ensure_ascii=False)}；归为{target}，需确认。'
    # Keep the original label visible even when the model filled the notes limit.
    return {**value, 'category': target, notes_field: (note + value[notes_field])[:notes_limit]}


def taxonomy_markdown():
    """Human-readable tables generated from the same source as the API."""
    lines = ['| 一级 | 二级 | 说明 |', '| --- | --- | --- |']
    for c in TAXONOMY['categories']:
        for s in c['children'] or [{'name': '', 'description': c['description']}]:
            lines.append(f'| {c["name"]} | {s["name"]} | {s["description"]} |')
    lines += ['', '## 旧分类映射', '', '| 旧值 | 新值 |', '| --- | --- |']
    for old, target in TAXONOMY['legacy_mappings'].items():
        lines.append(f'| {old or "空值"} | {target or "根据名称和照片补全"} |')
    return '\n'.join(lines)
