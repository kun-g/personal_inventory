"""Read-only completion projection and bounded photo observations.

Observations belong to existing recognition/batch snapshots, never to a todo
list. Only current user photos can cover angles; no inventory facts are inferred.
"""
import json

from inventory.errors import DomainError

ANGLES = ('front', 'back', 'label', 'ports', 'contents')
ISSUES = {
    'blur': '稳住相机，对焦在主体上后重拍',
    'glare': '改用侧面的柔光，避开标签和表面的反光',
    'background': '换成干净的纯色背景，让主体与背景分开',
    'cropped': '退后一点，把主体完整拍进画面',
}
PHOTO_PROMPT = '''
在本次识别的每件物品 JSON 中加 photo_assessments，不增加物品或推测参数。逐张判断该物品：index 为输入照片从1开始的序号；angles 只选 front（主体正面或全貌）、back（背面）、label（型号/规格/洗标/条码特写）、ports（接口）、contents（容器内容）。issues 只选 blur（模糊）、glare（反光）、background（背景乱）、cropped（主体截断）；showcase_ok 表示主体完整清晰、背景简单，适合展示。只报告能判断的照片，不抄录标签文字，不返回额外自由文本。例如："photo_assessments":[{"index":1,"angles":["front"],"issues":["background"],"showcase_ok":false}]。
'''
FRONT = {'angle': 'front', 'label': '主体全貌', 'tip': '放在干净的纯色背景上，完整拍下主体正面。'}


def normalize_assessments(raw, photos):
    """Bind model indices to trusted input photo IDs; discard malformed claims."""
    if not isinstance(raw, list):
        return []
    result, seen = [], set()
    for entry in raw[:40]:
        if not isinstance(entry, dict):
            continue
        index = entry.get('index')
        if type(index) is not int or not 1 <= index <= len(photos):
            continue
        photo = photos[index - 1]
        angles, issues = entry.get('angles'), entry.get('issues')
        if (photo in seen or not isinstance(angles, list) or not isinstance(issues, list)
                or any(not isinstance(a, str) or a not in ANGLES for a in angles)
                or any(not isinstance(i, str) or i not in ISSUES for i in issues)
                or type(entry.get('showcase_ok')) is not bool):
            continue
        seen.add(photo)
        result.append({'photo_id': photo, 'angles': list(dict.fromkeys(angles)),
                       'issues': list(dict.fromkeys(issues)), 'showcase_ok': entry['showcase_ok'] and not issues})
    return result


def bound_assessments(raw, photos):
    """Revalidate stored observations; clients cannot choose model provenance."""
    if not isinstance(raw, list):
        return []
    return normalize_assessments([
        {**row, 'index': photos.index(row['photo_id']) + 1}
        for row in raw if isinstance(row, dict) and row.get('photo_id') in photos
    ], photos)


def _observations(conn, item_id, photos):
    result = {}
    latest = None
    for job in conn.execute('SELECT * FROM recognition_jobs WHERE item_id=? ORDER BY rowid DESC', (item_id,)):
        job_photos = json.loads(job['photos'])
        if latest is None and set(job_photos) == set(photos):
            latest = {'status': job['status'], 'error': job['error'] if job['status'] == 'failed' else None}
        if job['status'] != 'ready' or not job['candidate']:
            continue
        candidate = json.loads(job['candidate'])
        for row in bound_assessments(candidate.get('photo_assessments'), job_photos):
            if row['photo_id'] in photos:
                result.setdefault(row['photo_id'], row)
    # Batch commit retains the trusted candidate, including its photo bindings.
    for batch in conn.execute("""SELECT b.candidates FROM batches b WHERE EXISTS
        (SELECT 1 FROM json_each(b.candidates) c WHERE json_extract(c.value,'$.id')=?)""", (item_id,)):
        for candidate in json.loads(batch['candidates']):
            if candidate.get('id') == item_id and candidate.get('saved'):
                for row in bound_assessments(candidate.get('photo_assessments'), candidate['photos']):
                    if row['photo_id'] in photos:
                        result.setdefault(row['photo_id'], row)
    return list(result.values()), latest


def completion(conn, item_id, *, showcase=None):
    from attributes import gap_report, schema_for
    row = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
    if row is None:
        raise DomainError('not_found', '物品不存在')
    item = dict(row)
    photos = json.loads(item['photos'])
    stored = conn.execute('SELECT document FROM item_attributes WHERE item_id=?', (item_id,)).fetchone()
    document = json.loads(stored['document']) if stored else {}
    schema = schema_for(item['category']) or {}
    checklist = schema.get('completion', {})
    gaps = gap_report(item['category'], document)
    observations, latest = _observations(conn, item_id, photos)
    suggestions = []
    coverage = {a for p in observations if not set(p['issues']) & {'blur', 'glare', 'cropped'} for a in p['angles']}
    for spec in checklist.get('photos', [FRONT]):
        angle = spec['angle']
        if angle in coverage:
            continue
        # A field-related angle becomes optional once the field is filled.
        fields = spec.get('fields', [])
        if fields and all(item.get(f) for f in fields):
            continue
        damaged = [p for p in observations if angle in p['angles'] and p['issues']]
        issues = list(dict.fromkeys(i for p in damaged for i in p['issues']))
        suggestions.append({'id': 'photo:' + angle, 'kind': 'photo', 'title': '补拍' + spec['label'],
                            'tip': '；'.join(ISSUES[i] for i in issues) if issues else spec['tip'],
                            'source': 'model' if issues else 'rule', 'target': {'angle': angle}})
    # Only make a quality claim if every current photo has been assessed.
    quality_known = bool(photos) and len(observations) == len(set(photos))
    selected = showcase or {}
    display_ready = (selected.get('resolved_kind') == 'cutout' or
                     selected.get('resolved_kind') in ('reference', 'generated') and selected.get('confirmed_by_user'))
    if quality_known and not any(p['showcase_ok'] for p in observations) and not display_ready:
        issues = list(dict.fromkeys(i for p in observations for i in p['issues']))
        tip = '；'.join(ISSUES[i] for i in issues) or FRONT['tip']
        front = next((s for s in suggestions if s['id'] == 'photo:front'), None)
        if front:
            front.update(tip=tip, source='model')
        else:
            suggestions.insert(0, {'id': 'photo:showcase', 'kind': 'photo', 'title': '拍一张适合展示的照片',
                                  'tip': tip, 'source': 'model', 'target': {'angle': 'front'}})
    for gap in gaps['missing'] + gaps['optional_missing']:
        suggestions.append({'id': 'attribute:' + gap['key'], 'kind': 'attribute',
                            'title': '补充' + gap['label'], 'tip': gap['capture'],
                            'source': 'rule', 'target': {'parameter': gap['key']}})
    for field, title in [('category', '分类'), *[(f, '型号') for f in checklist.get('fields', [])]]:
        if not item.get(field):
            suggestions.append({'id': 'field:' + field, 'kind': 'field', 'title': '补充' + title,
                                'tip': '填写已确认的信息即可。', 'source': 'rule', 'target': {'field': field}})
    evaluation = {**(latest or {'status': 'unassessed', 'error': None}), 'photos_assessed': quality_known}
    if evaluation['status'] == 'unassessed' and quality_known:
        evaluation['status'] = 'ready'
    return {'item_id': item_id, 'suggestions': suggestions, 'evaluation': evaluation}
