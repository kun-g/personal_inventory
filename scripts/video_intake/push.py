"""Step 4: send video candidates to the app's review queue (待整理) without touching inventory.

Run with the app's locked deps; talks only to the instance this checkout's .inventory.env points at:
  uv run --with-requirements requirements.lock.txt python scripts/video_intake/push.py VIDEO OUT_DIR

Until #6 / the grouped-batch endpoint exist this uses existing APIs: upload frames, POST /api/agent/batches,
POST /api/agent/batches/:id/manual (skips the local model's regrouping), then PUT /api/agent/batches/:id with
one candidate per segment. Batch and candidate ids are derived from the video + segment, so re-running
updates the same unsaved candidates instead of duplicating them. A batch's photo set is fixed, so when
re-picked frames change it, the unsaved candidates move to a new batch and leave the previous one.
"""
import argparse
import hashlib
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from inventory_mcp import InventoryClient, PhotoSource, configuration  # noqa: E402

MAX_BATCH_PHOTOS = 20
CARRY_WORDS = ('随身', '在用')


def fmt(t):
    return f'{int(t // 60):02d}:{t % 60:04.1f}'


def match_location(said, locations):
    by_code = {l['code']: l for l in locations}
    if any(w in said for w in CARRY_WORDS) and 'CARRY' in by_code:
        return by_code['CARRY'], '随身 / 在用'
    if said:
        for l in locations:
            if l['code'] in ('UNLOCATED', 'CARRY'):
                continue
            if l['name'] in said or said in l['name'] or l['code'].lower() in said.lower():
                return l, l['name']
    return by_code['UNLOCATED'], None


def spoken_quantity(c):
    """Quantity per the #5 decisions: unstated means one unit (exact 1); stated exact/estimate goes in the field,
    vague counts stay unknown."""
    q, precision = c.get('quantity'), c.get('precision')
    if not (c.get('narration_facts') or {}).get('quantity'):
        return 1.0, 'exact'
    if precision not in ('exact', 'estimate'):
        return None, 'unknown'
    try:
        q = float(q)
    except (TypeError, ValueError):
        return None, 'unknown'
    return (q, precision) if q > 0 else (None, 'unknown')


def notes(video_name, seg, c, said_location, matched):
    lines = []
    for x in seg['narration']:
        lines.append(f"讲解 [{fmt(x['start'])}–{fmt(x['end'])}]：「{x['text']}」")
    if not seg['narration']:
        lines.append('讲解：这段没有讲解，只根据画面识别。')
    facts = c.get('narration_facts') or {}
    quantity, precision = spoken_quantity(c)
    labels = {'model': '型号', 'use': '用途', 'origin': '来历',
              'condition': '状态（来自讲解，未写入状态字段）', 'other': '其他'}
    for k, label in labels.items():
        if facts.get(k):
            lines.append(f'讲解提供的{label}：{facts[k]}')
    if facts.get('quantity'):
        written = {'exact': f'已写入数量 {quantity:g}（精确）', 'estimate': f'已写入数量 {quantity:g}（估计）'}.get(precision, '说法不是具体数，数量保持未知')
        lines.append(f"讲解提供的数量：{facts['quantity']}，{written}，来自讲解。")
    else:
        lines.append(f"讲解没提数量，按一段一个实物单元记为精确 1 {c.get('unit') or '件'}。")
    src = c.get('field_sources') or {}
    from_narration = [f for f in ('name', 'model', 'category') if src.get(f) in ('narration', 'both')]
    if from_narration:
        lines.append('字段参考了讲解：' + '、'.join({'name': '名称', 'model': '型号', 'category': '分类'}[f] for f in from_narration))
    if c.get('evidence'):
        lines.append('证据：' + c['evidence'])
    if c.get('uncertainty'):
        lines.append('不确定：' + c['uncertainty'])
    if c.get('reshoot'):
        lines.append('补拍建议：' + c['reshoot'])
    if c.get('duplicate_hint'):
        lines.append('可能已在库存：' + c['duplicate_hint'] + '（未合并，请核对）')
    if c.get('segment_issue') not in (None, '', 'ok'):
        lines.append(f"切分提示：{c['segment_issue']} {c.get('segment_issue_note', '')}".strip())
    if said_location and not matched:
        lines.append(f'讲解位置「{said_location}」没有匹配到已有位置，暂放「未定位」。')
    if c.get('cover') is not None:
        lines.append(f"封面 {fmt(c['cover'])} 由视觉模型在清晰帧里按主体完整、居中、正面朝向打分选出。")
    lines.append(f"来源：视频 {video_name} 片段 {seg['id']}（{fmt(seg['start'])}–{fmt(seg['end'])}），"
                 f"截图 {'、'.join(fmt(t) for t in c['frame_times'])}；置信度 {c.get('confidence', '')}；#5 视频入库验证。")
    return '\n'.join(lines)[:5000]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('out')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    out = Path(args.out)
    video_name = Path(args.video).name
    segments = {s['id']: s for s in json.loads((out / 'segments.json').read_text())}
    candidates = json.loads((out / 'candidates.json').read_text())
    url, data = configuration(ROOT)
    if url.endswith(':8765'):
        raise SystemExit('拒绝写入 8765：请在 .inventory.env 设置本 worktree 端口')
    client = InventoryClient(url, data)
    # Stable namespace per video content (size + head) so a renamed copy maps to the same batches.
    with open(args.video, 'rb') as f:
        head = f.read(1 << 20)
    ns = uuid.uuid5(uuid.NAMESPACE_URL, 'video-intake:' + hashlib.sha256(head).hexdigest() + str(Path(args.video).stat().st_size))
    locations = client.json('GET', '/api/locations')

    rows = []
    for c in candidates:
        seg = segments[c['segment']]
        loc, matched = match_location(seg['location_said'], locations)
        rows.append({'segment': seg['id'], 'id': str(uuid.uuid5(ns, 'candidate:' + seg['id'])), 'files': c['frame_files'],
                     'location_id': loc['id'], 'location_name': loc['name'],
                     'fields': {'name': c['name'][:150] or '待确认物品', 'model': (c.get('model') or '')[:150],
                                'category': (c.get('category') or '')[:80], 'unit': (c.get('unit') or '件')[:20],
                                'notes': notes(video_name, seg, c, seg['location_said'], matched)},
                     'quantity': spoken_quantity(c)})
    # Candidates the user already saved are inventory items now; edit those in the app, never re-push them.
    saved = {i['id'] for i in client.json('GET', '/api/items')}
    for r in rows:
        if r['id'] in saved:
            print(r['segment'], r['fields']['name'], '已入库，跳过')
    rows = [r for r in rows if r['id'] not in saved]
    batches, current = [], []
    for r in rows:
        if current and sum(len(x['files']) for x in current) + len(r['files']) > MAX_BATCH_PHOTOS:
            batches.append(current)
            current = []
        current.append(r)
    if current:
        batches.append(current)
    if args.dry_run:
        for b in batches:
            for r in b:
                print(r['segment'], r['location_name'], r['fields']['name'], r['quantity'], '\n' + r['fields']['notes'] + '\n')
        return

    result_path = out / 'push_result.json'
    previous = json.loads(result_path.read_text())['batches'] if result_path.exists() else []
    report = []
    for n, group in enumerate(batches, 1):
        for r in group:
            r['photos'] = [client.upload(PhotoSource(path=str(Path(p).resolve()))) for p in r['files']]
        photos = list(dict.fromkeys(p for r in group for p in r['photos']))
        bid = str(uuid.uuid5(ns, f"batch:{group[0]['segment']}-{group[-1]['segment']}"))
        ours = {r['id'] for r in group}
        for old in previous:
            if not ours & set(old['candidates'].values()):
                continue
            prior = client.json('GET', f"/api/batches/{old['batch_id']}")
            if prior['photos'] == photos:
                continue
            # Photo set changed (re-picked frames): take our unsaved candidates out of the old batch.
            keep = [c for c in prior['candidates'] if c['saved'] or c['id'] not in ours]
            client.json('PUT', f"/api/agent/batches/{prior['id']}", json={'version': prior['version'], 'candidates': keep})
            bid = str(uuid.uuid5(ns, f"batch:{group[0]['segment']}-{group[-1]['segment']}:" + ','.join(photos)))
        batch = client.json('POST', '/api/agent/batches', json={'id': bid, 'operation_id': bid, 'reason': '视频片段收集',
            'photos': photos, 'location_id': group[0]['location_id']})
        bid = batch['id']  # the app returns an earlier batch with the same photo set
        if batch['status'] != 'ready':
            batch = client.json('POST', f'/api/agent/batches/{bid}/manual')
        saved = [c for c in batch['candidates'] if c['saved']]
        mine = [{'id': r['id'], **r['fields'], 'photos': r['photos'], 'location_id': r['location_id'], 'quantity': r['quantity'][0],
                 'precision': r['quantity'][1], 'condition': 'untested', 'identity': 'pending', 'selected': False}
                for r in group if r['id'] not in {c['id'] for c in saved}]
        batch = client.json('PUT', f'/api/agent/batches/{bid}', json={'version': batch['version'], 'candidates': saved + mine})
        report.append({'batch_id': bid, 'segments': [r['segment'] for r in group],
                       'candidates': {r['segment']: r['id'] for r in group}, 'photos': len(photos),
                       'location': group[0]['location_name']})
        print(f"batch {n}: {bid} {len(photos)} photos, {len(batch['candidates'])} candidates ({group[0]['segment']}–{group[-1]['segment']})")
    result_path.write_text(json.dumps({'url': url, 'batches': report}, ensure_ascii=False, indent=1))
    client.close()


if __name__ == '__main__':
    main()
