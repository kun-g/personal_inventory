"""User-supplied quantities stay grounded in notes and require review before inventory."""
import io

from PIL import Image, ImageDraw
import pytest

import batches
from test_app import H, app, client, location, photo, uid


def collect(app, client, location, monkeypatch, rows, *, note='', photo_notes=None, photos=None):
    photos = photos or [photo(client)[0]]
    monkeypatch.setattr(batches, 'vision_json', lambda *args: {'items': rows})
    response = client.post('/api/batches', headers=H, json=dict(
        id=uid(), photos=photos, location_id=location, note=note, photo_notes=photo_notes or {}))
    assert response.status_code == 201
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + response.json['id']).json
    assert batch['status'] == 'ready'
    assert client.get('/api/items').json == []
    return batch


def model_row(**values):
    return dict(name='元件', category='电子元器件/被动元件', notes='模型证据', photo_indices=[1], **values)


@pytest.mark.parametrize('source', ['batch', 'photo'])
@pytest.mark.parametrize('text,quantity,precision,unit', [
    ('这些板子共有 3 块。', 3, 'exact', '块'),
    ('这里有两袋。', 2, 'exact', '袋'),
    ('大概 40 根', 40, 'estimate', '根'),
    ('50 个左右', 50, 'estimate', '个'),
    ('线材长 1.5 米', 1.5, 'exact', '米'),
    ('这一格剩 0 个', 0, 'exact', '个'),
    ('这是买板子时送的配件', None, 'unknown', '件'),
    ('几十个', None, 'unknown', '件'),
])
def test_quantity_from_user_notes_survives_feedback_and_commit(
        app, client, location, monkeypatch, source, text, quantity, precision, unit):
    pid = photo(client)[0]
    annotation = {'note': text} if source == 'batch' else {'photo_notes': {pid: text}}
    row = model_row(quantity=quantity, precision=precision, unit=unit,
                    quantity_quote=text if quantity is not None else '')
    batch = collect(app, client, location, monkeypatch, [row], photos=[pid], **annotation)
    candidate = batch['candidates'][0]
    assert (candidate['quantity'], candidate['precision'], candidate['unit']) == (quantity, precision, unit)
    assert not candidate['selected'] and not candidate['saved']
    assert text in candidate['notes']
    if quantity is not None:
        assert '数量来自说明：' + text in candidate['notes']
    response = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidate_ids=[candidate['id']], opinion='请核对型号'))
    assert response.status_code == 202 and app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    assert batch['feedback'][0]['status'] == 'ready'
    candidate = batch['candidates'][0]
    assert (candidate['quantity'], candidate['precision'], candidate['unit']) == (quantity, precision, unit)
    if quantity is not None:
        assert candidate['notes'].count('数量来自说明：') == 1
    candidate['selected'] = True
    response = client.post('/api/batches/' + batch['id'] + '/commit', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidates=[candidate]))
    assert response.status_code == 200
    item = client.get('/api/items').json[0]
    assert (item['quantity'], item['precision'], item['unit']) == (quantity, precision, unit)
    assert text in item['notes']


@pytest.mark.parametrize('note', ['', '这是开发板'])
def test_visible_count_without_user_quantity_is_ignored(app, client, location, monkeypatch, note):
    image = Image.new('RGB', (160, 80), 'white')
    draw = ImageDraw.Draw(image)
    for x in (10, 60, 110):
        draw.rectangle((x, 20, x + 30, 60), fill='blue')
    raw = io.BytesIO()
    image.save(raw, 'PNG')
    pid = client.post('/api/photos', headers=H, data={'photo': (io.BytesIO(raw.getvalue()), 'three.png')}).json['id']
    while app.run_photo_job():
        pass
    # Even a model claiming a quote cannot turn a visible count into user-provided evidence.
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    batch = collect(app, client, location, monkeypatch, [row], photos=[pid], note=note)
    candidate = batch['candidates'][0]
    assert candidate['quantity'] is None and candidate['precision'] == 'unknown'
    assert '数量来自说明' not in candidate['notes']


@pytest.mark.parametrize('invalid', [
    {'quantity': -1}, {'quantity': True}, {'quantity': '3'}, {'quantity': None},
    {'quantity': float('nan')}, {'quantity': float('inf')}, {'quantity': 1e9 + 1},
    {'quantity': 10 ** 400}, {'precision': 'invalid'}, {'precision': 'unknown'},
    {'precision': []}, {'unit': ''}, {'unit': ' '}, {'unit': 3}, {'unit': '个' * 21}, {'unit': '袋'},
    {'quantity_quote': ''}, {'quantity_quote': None}, {'quantity_quote': ['3 块']},
    {'quantity_quote': '4 块'}, {'quantity_quote': '字' * 1001},
])
def test_invalid_extraction_keeps_usable_unknown_candidate(app, client, location, monkeypatch, invalid):
    values = dict(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    values.update(invalid)
    batch = collect(app, client, location, monkeypatch, [model_row(**values)], note='我有 3 块')
    candidate = batch['candidates'][0]
    assert candidate['name'] == '元件'
    assert candidate['quantity'] is None and candidate['precision'] == 'unknown' and candidate['unit'] == '件'
    assert '我有 3 块' in candidate['notes']
    assert '数量来自说明' not in candidate['notes']


def two_photos(app, client):
    first = photo(client)[0]
    image = io.BytesIO()
    Image.new('RGB', (80, 60), (120, 50, 70)).save(image, 'PNG')
    second = client.post('/api/photos', headers=H, data={'photo': (io.BytesIO(image.getvalue()), 'other.png')}).json['id']
    while app.run_photo_job():
        pass
    return [first, second]


def test_quantity_quote_cannot_come_from_another_photos_notes(app, client, location, monkeypatch):
    first, second = two_photos(app, client)
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    batch = collect(app, client, location, monkeypatch, [row, {**row, 'photo_indices': [2]}],
                    photos=[first, second], photo_notes={first: '板子', second: '3 块'})
    assert batch['candidates'][0]['quantity'] is None
    assert batch['candidates'][1]['quantity'] == 3


def test_fake_group_recognizer_cannot_bypass_quantity_provenance(app, client, location, monkeypatch):
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    app.config['GROUP_RECOGNIZER'] = lambda *args, **kwargs: [row]
    batch = collect(app, client, location, monkeypatch, [], note='没有数量信息')
    assert batch['candidates'][0]['quantity'] is None


def test_merging_quantified_candidates_resets_quantity(app, client, location, monkeypatch):
    photos = two_photos(app, client)
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    batch = collect(app, client, location, monkeypatch, [row, {**row, 'photo_indices': [2]}],
                    photos=photos, photo_notes={p: '3 块' for p in photos})
    assert all(r['quantity'] == 3 for r in batch['candidates'])
    monkeypatch.setattr(batches, 'vision_json', lambda *args: {'items': [{**row, 'photo_indices': [1, 2]}]})
    response = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidate_ids=[r['id'] for r in batch['candidates']],
        opinion='这些照片属于同一件实物，请合并为一件；数量保持未知。'))
    assert response.status_code == 202 and app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    assert batch['feedback'][0]['status'] == 'ready'
    assert len(batch['candidates']) == 1
    candidate = batch['candidates'][0]
    assert candidate['quantity'] is None and candidate['precision'] == 'unknown'
    assert '3 块' in candidate['notes'] and '数量来自说明' not in candidate['notes']


def test_long_quantity_quote_preserves_source_and_can_commit(app, client, location, monkeypatch):
    photos = two_photos(app, client)
    note = '字' * 995 + '有 3 块'
    row = {**model_row(quantity=3, precision='exact', unit='块', quantity_quote=note),
           'notes': '证' * 1000, 'photo_indices': [1, 2]}
    batch = collect(app, client, location, monkeypatch, [row], photos=photos,
                    note=note, photo_notes={photos[0]: '甲' * 1000, photos[1]: '乙' * 1000})
    candidate = batch['candidates'][0]
    assert candidate['quantity'] == 3 and len(candidate['notes']) <= 5000
    for text in (note, *batch['photo_notes'].values()):
        assert text in candidate['notes']
    assert '数量来自说明：' + note in candidate['notes']
    candidate['selected'] = True
    response = client.post('/api/batches/' + batch['id'] + '/commit', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidates=[candidate]))
    assert response.status_code == 200
