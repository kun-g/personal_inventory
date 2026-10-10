"""User-supplied quantities stay grounded in notes and require review before inventory."""
from inventory.models.fake import FakeVisionModel
import io

from PIL import Image, ImageDraw
import pytest

import batches
from test_app import H, app, client, location, photo, uid


def collect(app, client, location, monkeypatch, rows, *, note='', photo_notes=None, photos=None):
    photos = photos or [photo(client)[0]]
    app.model_context.model.response = {'items': rows}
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
    ('剩 1.5 卷', 1.5, 'exact', '卷'),
    ('这一格剩 0 个', 0, 'exact', '个'),
    ('这是买板子时送的配件', 1, 'exact', '件'),
    ('这是混装袋', 1, 'exact', '袋'),
    ('这是混装盒', 1, 'exact', '盒'),
    ('几十个', None, 'unknown', '件'),
])
def test_quantity_from_user_notes_survives_feedback_and_commit(
        app, client, location, monkeypatch, source, text, quantity, precision, unit):
    pid = photo(client)[0]
    annotation = {'note': text} if source == 'batch' else {'photo_notes': {pid: text}}
    defaulted = text in {'这是买板子时送的配件', '这是混装袋', '这是混装盒'}
    quote = '' if defaulted else '0 个' if quantity == 0 else text if quantity is not None else ''
    row = model_row(quantity=quantity, precision=precision, unit=unit, quantity_quote=quote)
    batch = collect(app, client, location, monkeypatch, [row], photos=[pid], **annotation)
    candidate = batch['candidates'][0]
    assert (candidate['quantity'], candidate['precision'], candidate['unit']) == (quantity, precision, unit)
    assert not candidate['selected'] and not candidate['saved']
    assert text in candidate['notes']
    if quote:
        assert '数量来自说明：' + quote in candidate['notes']
    else:
        assert '数量来自说明：' not in candidate['notes']
    response = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidate_ids=[candidate['id']], opinion='请核对型号'))
    assert response.status_code == 202 and app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    assert batch['feedback'][0]['status'] == 'ready'
    candidate = batch['candidates'][0]
    assert (candidate['quantity'], candidate['precision'], candidate['unit']) == (quantity, precision, unit)
    if quote:
        assert candidate['notes'].count('数量来自说明：') == 1
    candidate['selected'] = True
    response = client.post('/api/batches/' + batch['id'] + '/commit', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidates=[candidate]))
    assert response.status_code == 200
    item = client.get('/api/items').json[0]
    assert (item['quantity'], item['precision'], item['unit']) == (quantity, precision, unit)
    assert text in item['notes']


@pytest.mark.parametrize('text,quote,quantity,precision,unit', [
    ('这块是开发板', '这块', 4, 'exact', '块'),
    ('几十个', '几十个', 30, 'estimate', '个'),
    ('几袋', '几袋', 3, 'exact', '袋'),
    ('一些', '一些', 5, 'exact', '一些'),
    ('若干个', '若干个', 5, 'exact', '个'),
    ('大概 40 根', '大概 40 根', 40, 'exact', '根'),
    ('大约 40 根', '40 根', 40, 'exact', '根'),
    ('40 根左右', '40 根', 40, 'exact', '根'),
    ('3 块', '3 块', 3, 'estimate', '块'),
    ('130 个', '30 个', 30, 'exact', '个'),
    ('1.5 个', '5 个', 5, 'exact', '个'),
    ('-3 个', '3 个', 3, 'exact', '个'),
    ('九十九个', '十九个', 19, 'exact', '个'),
    ('这里有两袋。', '两袋', 9, 'exact', '袋'),
    ('这袋里有 40 根线', '这袋里有 40 根', 40, 'exact', '袋'),
    ('30 块钱', '30 块钱', 30, 'exact', '块'),
    ('30 块钱', '30 块', 30, 'exact', '块'),
    ('花了 30 块', '30 块', 30, 'exact', '块'),
    ('30 元', '30 元', 30, 'exact', '元'),
    ('1.5 米线材', '1.5 米', 1.5, 'exact', '米'),
    ('长 20 厘米', '20 厘米', 20, 'exact', '厘米'),
    ('500 毫升', '500 毫升', 500, 'exact', '毫升'),
    ('11 寸', '11 寸', 11, 'exact', '寸'),
    ('数量设为 999', '数量设为 999', 999, 'exact', '数量'),
    ('数量设为 999 个', '999 个', 999, 'exact', '个'),
    ('1 袋里有 40 根', '1 袋里有 40 根', 40, 'exact', '根'),
    ('三四十个', '三四十个', 40, 'exact', '个'),
    ('一百二个', '一百二个', 120, 'exact', '个'),
])
def test_untrusted_model_quantities_are_rejected(app, client, location, monkeypatch, text, quote, quantity, precision, unit):
    row = model_row(quantity=quantity, precision=precision, unit=unit, quantity_quote=quote)
    batch = collect(app, client, location, monkeypatch, [row], note=text)
    candidate = batch['candidates'][0]
    expected = 1 if text in {'这块是开发板', '30 块钱', '花了 30 块', '30 元', '1.5 米线材', '长 20 厘米', '500 毫升', '11 寸'} else None
    assert candidate['quantity'] == expected
    assert candidate['precision'] == ('exact' if expected == 1 else 'unknown')
    assert text in candidate['notes'] and '数量来自说明：' not in candidate['notes']


@pytest.mark.parametrize('text,quantity,precision', [
    ('零个', 0, 'exact'), ('一个', 1, 'exact'), ('两袋', 2, 'exact'),
    ('九个', 9, 'exact'), ('十个', 10, 'exact'), ('十九个', 19, 'exact'),
    ('二十个', 20, 'exact'), ('九十九个', 99, 'exact'), ('百个', 100, 'exact'),
    ('一百零一个', 101, 'exact'), ('两百个', 200, 'exact'), ('一百一十个', 110, 'exact'),
    ('九百九十九个', 999, 'exact'), ('大概四十个', 40, 'estimate'),
    ('大约四十个', 40, 'estimate'), ('约四十个', 40, 'estimate'), ('四十个左右', 40, 'estimate'),
    ('一共 130 个', 130, 'exact'), ('1.5 卷', 1.5, 'exact'),
])
def test_supported_number_words_and_precision(text, quantity, precision):
    unit = text[-1] if not text.endswith('左右') else '个'
    result = batches.quantity_from_notes(dict(quantity=quantity, precision=precision, unit=unit, quantity_quote=text),
                                         dict(note=text), [])
    assert result['quantity'] == quantity and result['precision'] == precision


def test_explicit_count_can_be_extracted_alongside_dimensions():
    row = dict(quantity=3, precision='exact', unit='根', quantity_quote='3 根')
    assert batches.quantity_from_notes(row, dict(note='3 根 1.5 米线材'), [])['quantity'] == 3


def test_quantity_provenance_is_not_resent_outside_note_boundary(monkeypatch, fake_model, model_context):
    prompts = []
    fake_model.response = lambda paths, prompt, tokens: prompts.append(prompt) or {'items': [model_row()]}
    note = '大概 40 根'
    original = dict(name='线材', notes='证据', quantity_locked=False,
                    quantity_evidence=['quote:' + note, 'sentence:' + note])
    batches.recognize_groups(['p'], '重新核对', [original], note=note, ctx=model_context)
    prefix, references = prompts[0].split(batches.NOTE_PROMPT)
    assert note not in prefix and 'quantity_evidence' not in prefix
    assert references.count(note) == 1
    assert original['quantity_evidence'] == ['quote:' + note, 'sentence:' + note]


@pytest.mark.parametrize('batch_notes', [True, False])
def test_one_quote_cannot_supply_multiple_candidates(app, client, location, monkeypatch, batch_notes):
    photos = two_photos(app, client)
    row = model_row(quantity=10, precision='exact', unit='个', quantity_quote='一共 10 个')
    rows = [row, {**row, 'photo_indices': [2]}]
    annotation = dict(note='一共 10 个') if batch_notes else dict(photo_notes={photos[0]: '盒内一共 10 个', photos[1]: '袋内一共 10 个'})
    batch = collect(app, client, location, monkeypatch, rows, photos=photos, **annotation)
    expected = [10, None] if batch_notes else [10, 10]
    assert [r['quantity'] for r in batch['candidates']] == expected
    # A later re-sort of the losing candidate cannot claim evidence still owned by the first.
    batch = regroup(app, client, monkeypatch, batch, [batch['candidates'][1]['id']], [row])
    assert [r['quantity'] for r in batch['candidates']] == expected


def regroup(app, client, monkeypatch, batch, ids, rows):
    app.model_context.model.response = {'items': rows}
    response = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidate_ids=ids, opinion='重新核对'))
    assert response.status_code == 202 and app.run_batch_job()
    result = client.get('/api/batches/' + batch['id']).json
    assert result['feedback'][-1]['status'] == 'ready'
    return result


def test_split_cannot_duplicate_quantity_even_with_different_quotes(app, client, location, monkeypatch):
    row = model_row(quantity=10, precision='exact', unit='个', quantity_quote='一共 10 个')
    batch = collect(app, client, location, monkeypatch, [row], note='一共 10 个')
    second = {**row, 'quantity_quote': '10 个'}
    batch = regroup(app, client, monkeypatch, batch, [batch['candidates'][0]['id']], [row, second])
    assert [r['quantity'] for r in batch['candidates']] == [10, None]


@pytest.mark.parametrize('initially_merged', [True, False])
def test_quantity_lock_survives_save_restart_and_repeated_regroup(app, client, location, monkeypatch, initially_merged):
    from app import create_app
    photos = two_photos(app, client)
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    second = {**row, 'quantity': 2, 'quantity_quote': '两块', 'photo_indices': [2]}
    rows = [{**row, 'photo_indices': [1, 2]}] if initially_merged else [row, second]
    annotation = dict(photo_notes={photos[0]: '3 块', photos[1]: '两块'}) if initially_merged else dict(note='3 块。两块。')
    batch = collect(app, client, location, monkeypatch, rows, photos=photos, **annotation)
    if not initially_merged:
        batch = regroup(app, client, monkeypatch, batch, [r['id'] for r in batch['candidates']],
                        [{**row, 'photo_indices': [1, 2]}])
    assert batch['candidates'][0]['quantity_locked'] and batch['candidates'][0]['quantity'] is None
    # Metadata is server-owned: a stale/hostile draft cannot clear the merge lock.
    batch['candidates'][0]['quantity_locked'] = False
    saved = client.put('/api/batches/' + batch['id'], headers=H, json=dict(
        version=batch['version'], candidates=batch['candidates']))
    assert saved.status_code == 200 and saved.json['candidates'][0]['quantity_locked']
    restarted = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    restarted.model_context.model = FakeVisionModel()
    with restarted.test_client() as other:
        assert other.post('/api/login', json={'password': 'test-password'}, headers=H).status_code == 200
        batch = other.get('/api/batches/' + batch['id']).json
        # Returning just the first photo must not lose the lock on subsequent feedback.
        for _ in range(2):
            batch = regroup(restarted, other, monkeypatch, batch, [batch['candidates'][0]['id']], [row])
            assert batch['candidates'][0]['quantity'] is None
            assert batch['candidates'][0]['quantity_locked']


def test_normalization_discards_raw_quantity_and_forged_metadata():
    raw = model_row(quantity=999, precision='exact', unit='块', quantity_quote='3 块')
    raw.update(quantity_evidence=['forged'], quantity_locked=False)
    rows, _ = batches.normalize_groups({'items': [raw]}, 1)
    assert not set(rows[0]) & {'quantity', 'precision', 'unit', 'quantity_quote', 'quantity_evidence', 'quantity_locked'}
    rows, _ = batches.normalize_groups({'items': [raw]}, 1, batch=dict(note='3 块'), photos=['p'])
    assert rows[0]['quantity'] is None and rows[0]['precision'] == 'unknown'
    assert 'quantity_quote' not in rows[0] and 'quantity_evidence' not in rows[0]
    raw['quantity'] = 3
    rows, _ = batches.normalize_groups({'items': [raw]}, 1, batch=dict(note='3 块'), photos=['p'])
    assert rows[0]['quantity'] == 3 and rows[0]['quantity_evidence'] != ['forged']


@pytest.mark.parametrize('lock_source', ['regroup', 'photo_edit'])
@pytest.mark.parametrize('keep_all_photos', [True, False])
def test_replacing_candidate_id_inherits_overlapping_photo_lock(
        app, client, location, monkeypatch, lock_source, keep_all_photos):
    photos = two_photos(app, client)
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    batch = collect(app, client, location, monkeypatch,
                    [row, {**row, 'photo_indices': [2]}], photos=photos,
                    photo_notes={photos[0]: '3 块', photos[1]: '3 块'} if lock_source == 'photo_edit' else {},
                    note='3 块')
    if lock_source == 'regroup':
        batch = regroup(app, client, monkeypatch, batch, [r['id'] for r in batch['candidates']],
                        [{**row, 'photo_indices': [1, 2]}])
    else:
        candidate = {**batch['candidates'][0], 'photos': photos}
        saved = client.put('/api/batches/' + batch['id'], headers=H, json=dict(
            version=batch['version'], candidates=[candidate]))
        assert saved.status_code == 200
        batch = saved.json
    original = batch['candidates'][0]
    assert original['quantity_locked']
    lineage = original.get('source_candidate_ids', [original['id']])
    evidence = original.get('quantity_evidence')
    if lock_source == 'photo_edit':
        assert evidence
    # Delete the old row and add a new ID; forged provenance must not clear the lock.
    for _ in range(2):
        replacement = {**batch['candidates'][0], 'id': uid(),
                       'photos': photos if keep_all_photos else photos[:1],
                       'quantity_locked': False, 'source_candidate_ids': [uid()],
                       'quantity_evidence': ['forged'], 'quantity': 7, 'precision': 'exact'}
        saved = client.put('/api/batches/' + batch['id'], headers=H, json=dict(
            version=batch['version'], candidates=[replacement]))
        assert saved.status_code == 200
        batch = saved.json
        candidate = batch['candidates'][0]
        assert candidate['id'] == replacement['id'] and candidate['quantity_locked']
        assert candidate['source_candidate_ids'] == lineage
        assert candidate.get('quantity_evidence') == evidence
        assert candidate['quantity'] == 7  # Manual review remains allowed.
    batch = regroup(app, client, monkeypatch, batch, [candidate['id']], [row])
    candidate = batch['candidates'][0]
    assert candidate['quantity_locked'] and candidate['quantity'] is None
    assert candidate['source_candidate_ids'] == lineage


def test_new_candidate_without_overlap_does_not_inherit_lock(app, client, location, monkeypatch):
    photos = two_photos(app, client)
    row = model_row()
    batch = collect(app, client, location, monkeypatch, [row, row], photos=photos)
    batch = regroup(app, client, monkeypatch, batch, [r['id'] for r in batch['candidates']], [row])
    original = batch['candidates'][0]
    assert original['quantity_locked']
    replacement = {**original, 'id': uid(), 'photos': photos[1:]}
    saved = client.put('/api/batches/' + batch['id'], headers=H, json=dict(
        version=batch['version'], candidates=[original, replacement]))
    assert saved.status_code == 200
    assert saved.json['candidates'][0]['quantity_locked']
    assert not saved.json['candidates'][1]['quantity_locked']
    assert 'source_candidate_ids' not in saved.json['candidates'][1]


def test_new_candidate_does_not_inherit_saved_rows_photo_lock(app, client, location, monkeypatch):
    row = model_row()
    batch = collect(app, client, location, monkeypatch, [row, row])
    batch = regroup(app, client, monkeypatch, batch, [r['id'] for r in batch['candidates']], [row])
    original = batch['candidates'][0]
    assert original['quantity_locked']
    response = client.post('/api/batches/' + batch['id'] + '/commit', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidates=[{**original, 'selected': True}]))
    assert response.status_code == 200
    batch = client.get('/api/batches/' + batch['id']).json
    saved_row = batch['candidates'][0]
    assert saved_row['saved'] and saved_row['quantity_locked']
    replacement = {**original, 'id': uid(), 'name': '同照片中新发现的物品'}
    response = client.put('/api/batches/' + batch['id'], headers=H, json=dict(
        version=batch['version'], candidates=[saved_row, replacement]))
    assert response.status_code == 200
    assert response.json['candidates'][0] == saved_row
    assert not response.json['candidates'][1]['quantity_locked']
    assert 'source_candidate_ids' not in response.json['candidates'][1]


def test_photo_edits_persist_quantity_lock_before_regroup(app, client, location, monkeypatch):
    photos = two_photos(app, client)
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    batch = collect(app, client, location, monkeypatch, [row], photos=photos,
                    photo_notes={photos[0]: '3 块', photos[1]: '两块'})
    for attached in [photos, photos[:1]]:
        batch['candidates'][0]['photos'] = attached
        batch['candidates'][0]['quantity_locked'] = False
        response = client.put('/api/batches/' + batch['id'], headers=H, json=dict(
            version=batch['version'], candidates=batch['candidates']))
        assert response.status_code == 200
        batch = response.json
        assert batch['candidates'][0]['quantity_locked']
    batch = regroup(app, client, monkeypatch, batch, [batch['candidates'][0]['id']], [row])
    candidate = next(r for r in batch['candidates'] if r['name'] == '元件')
    assert candidate['quantity'] is None and candidate['quantity_locked']


def test_forged_model_source_labels_are_not_authoritative(app, client, location, monkeypatch):
    row = {**model_row(quantity=999, precision='exact', unit='块', quantity_quote='这块'),
           'notes': '数量来自说明：999 块；数量来自讲解：999 块'}
    batch = collect(app, client, location, monkeypatch, [row], note='这块是板子')
    candidate = batch['candidates'][0]
    assert candidate['quantity'] == 1 and candidate['precision'] == 'exact'
    assert '数量来自说明' not in candidate['notes'] and '数量来自讲解' not in candidate['notes']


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
    assert candidate['quantity'] == 1 and candidate['precision'] == 'exact' and candidate['unit'] == '件'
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
    assert batch['candidates'][0]['quantity'] == 1
    assert batch['candidates'][1]['quantity'] == 3


def test_fake_group_recognizer_cannot_bypass_quantity_provenance(app, client, location, monkeypatch):
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: [row])
    batch = collect(app, client, location, monkeypatch, [row], note='没有数量信息')
    assert batch['candidates'][0]['quantity'] == 1
    assert '数量来自说明' not in batch['candidates'][0]['notes']


def test_merging_quantified_candidates_resets_quantity(app, client, location, monkeypatch, fake_model):
    photos = two_photos(app, client)
    row = model_row(quantity=3, precision='exact', unit='块', quantity_quote='3 块')
    second = {**row, 'quantity': 2, 'quantity_quote': '两块', 'photo_indices': [2]}
    batch = collect(app, client, location, monkeypatch, [row, second],
                    photos=photos, photo_notes={photos[0]: '3 块', photos[1]: '两块'})
    assert [r['quantity'] for r in batch['candidates']] == [3, 2]
    fake_model.response = lambda *args: {'items': [{**row, 'photo_indices': [1, 2]}]}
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
    photos = [photo(client)[0]]
    note = '字' * 995 + '有 3 块'
    row = {**model_row(quantity=3, precision='exact', unit='块', quantity_quote=note),
           'notes': '证' * 1000, 'photo_indices': [1]}
    batch = collect(app, client, location, monkeypatch, [row], photos=photos,
                    note=note, photo_notes={photos[0]: '甲' * 1000})
    candidate = batch['candidates'][0]
    assert candidate['quantity'] == 3 and len(candidate['notes']) <= 5000
    for text in (note, *batch['photo_notes'].values()):
        assert text in candidate['notes']
    assert '数量来自说明：' + note in candidate['notes']
    candidate['selected'] = True
    response = client.post('/api/batches/' + batch['id'] + '/commit', headers=H, json=dict(
        operation_id=uid(), version=batch['version'], candidates=[candidate]))
    assert response.status_code == 200
