"""Approved taxonomy and conservative, reviewable legacy suggestions."""
import json
from pathlib import Path

TAXONOMY = json.loads(Path(__file__).with_name('taxonomy.json').read_text(encoding='utf-8'))
GROUPS = {c['name']: c for c in TAXONOMY['categories']}
PARENTS = frozenset(GROUPS)
LEAVES = frozenset(c['name'] + '/' + s['name'] for c in GROUPS.values() for s in c['children'])
CATEGORY_VALUES = PARENTS | LEAVES
CONFIRMABLE_VALUES = LEAVES | frozenset(c['name'] for c in GROUPS.values() if not c['children'])


def category_table():
    """Public labels only; migration keywords are not frontend choices."""
    return [{'name': c['name'], 'children': [s['name'] for s in c['children']]}
            for c in TAXONOMY['categories']]


def category_values(*, leaves_only=False):
    """Shared immutable labels; leaves include primary categories without children."""
    return CONFIRMABLE_VALUES if leaves_only else CATEGORY_VALUES


def prompt_categories():
    # Include every approved child; compact punctuation keeps the prompts short.
    return '；'.join(c['name'] + ('/' + '、'.join(s['name'] for s in c['children'])
                                if c['children'] else '') for c in TAXONOMY['categories'])


def suggest_category(name, model, category):
    """Return (suggestion, basis, needs_confirmation), without consulting a model."""
    old = category.strip()
    if old in LEAVES:
        return old, '已是分类表中的二级分类', False
    mapped = TAXONOMY['legacy_mappings'].get(old, old)
    basis = f'旧值映射：{old or "（空）"} → {mapped}' if mapped != old else '沿用已有一级分类'
    if mapped in LEAVES:
        return mapped, basis, False
    if mapped in GROUPS and not GROUPS[mapped]['children']:
        return mapped, basis + '；分类表未设二级', False

    # A legacy primary mapping limits inference to its children. Conflicting hits
    # keep the primary instead of guessing which part of a set is the main item.
    scope = [GROUPS[mapped]] if mapped in GROUPS else GROUPS.values()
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
        target = mapped if mapped in GROUPS else next(iter(parents)) if len(parents) == 1 else (old or '其他')
        return target, f'名称/型号同时命中：{"、".join(matches)}；保留一级或原值，需确认', True
    target = mapped or '其他'
    return target, '名称/型号不足以确定分类表中的二级；需确认并查看照片，必要时建议新增分类', True


def normalize_model_result(value, notes_field, limits):
    """Audit the original label, normalize, then truncate all text in one place."""
    result = dict(value)
    original = value['category']
    if original not in CATEGORY_VALUES:
        label = original.strip().replace('：', '/').replace(':', '/')
        if label in CATEGORY_VALUES:
            target = label
        else:
            primary = label.partition('/')[0]
            hint = primary if primary in PARENTS else label
            target, _, _ = suggest_category(value['name'], value['model'], hint)
            if target not in CATEGORY_VALUES:
                target = primary if primary in PARENTS else '其他'
        note = f'归为{target}，需确认。模型原分类：{json.dumps(original, ensure_ascii=False)}。'
        result.update(category=target, **{notes_field: note + value[notes_field]})
    return {**result, **{key: result[key][:limit] for key, limit in limits.items()}}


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
