"""Standalone review: synthetic photos only, never connects to inventory."""
import copy
import io
import json
import threading
import httpx
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image, ImageDraw

from scripts.inventory_review.server import Conflict, EntryValidationError, ReviewStore, make_server


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def make_review(directory):
    directory.mkdir(exist_ok=True)
    image = Image.new('RGB', (600, 400), '#eee9dc')
    draw = ImageDraw.Draw(image)
    draw.rectangle((60, 80, 240, 280), fill='#147b88')
    draw.ellipse((360, 120, 540, 320), fill='#db9341')
    image.save(directory / 'shared.png')
    Image.new('RGB', (200, 400), '#cad').save(directory / 'other.png')
    seed = {'schema_version': 2, 'review_id': 'synthetic-review', 'title': '工作台批量核对',
            'photos': [{'id': 'shared', 'path': 'shared.png'}, {'id': 'other', 'path': 'other.png'}],
            'locations': [{'id': 'desk', 'name': '工作台'}],
            'inventory': [{'id': 'old-a', 'name': '蓝色盒', 'location_id': 'desk'}],
            'candidates': [
                {'review_id': 'A01', 'name': '蓝色盒', 'region': '桌面', 'target_item_id': 'old-a',
                 'inventory_state': 'possible_match', 'images': [{'photo_id': 'shared', 'boxes': [[.1, .2, .3, .5]]}]},
                {'review_id': 'A02', 'name': '橙色杯', 'region': '桌面', 'images': [{'photo_id': 'shared', 'boxes': [[.6, .3, .3, .5], [.65, .4, .1, .1]]}]},
                {'review_id': 'A03', 'name': '无定位候选', 'region': '层架', 'images': [{'photo_id': 'other'}]},
                {'review_id': 'A04', 'name': '非法框候选', 'region': '层架', 'images': [{'photo_id': 'shared', 'boxes': [[.8, .1, .4, .3]]}]},
            ]}
    write_json(directory / 'seed.json', seed)
    return seed


@pytest.fixture
def review(tmp_path):
    make_review(tmp_path)
    return ReviewStore(tmp_path)


def annotation(**values):
    return dict(choice='new', name='橙色杯', model='', location_id='', precision='exact', quantity=None,
                unit='', notes='保留原标注', **values)


def payload(store, answers, revision=0, manual=None):
    return {'schema_version': 2, 'review_id': store.review_id, 'base_revision': revision,
            'answers': answers, 'manual': manual or []}


def round_for(saved, round_id='r1', kind='created', review_id='A02', item_id='stock-new'):
    return {'round_id': round_id, 'status': 'applied', 'source_revision': saved['revision'],
            'source_answers': copy.deepcopy(saved['answers']), 'source_manual': copy.deepcopy(saved['manual']),
            kind: [{'review_id': review_id, 'item_id': item_id, 'name': '橙色杯', 'operation_id': 'op1', 'history_id': 10}]}


def test_shared_photo_association_and_invalid_seed_boxes(review):
    rows = review.by_id
    assert rows['A01']['images'][0]['url'] == rows['A02']['images'][0]['url']
    assert len(rows['A02']['images'][0]['boxes']) == 2
    assert rows['A03']['images'][0]['boxes'] == []
    assert rows['A04']['images'][0]['boxes'] == []
    assert '无定位' in rows['A04']['images'][0]['box_warning']
    assert 'shared.png' not in json.dumps(review.published)
    assert str(review.directory) not in json.dumps(review.published)


@pytest.mark.parametrize('box', [[-.1, .1, .2, .2], [.8, 0, .3, .2], [0, 0, 0, 1], [True, 0, .2, .2],
                                  [0, 0, float('nan'), .5], [0, 0, float('inf'), .5], [0, 0, 1], 'wrong'])
def test_invalid_annotation_coordinates_report_entry_and_never_write(review, box):
    with pytest.raises(EntryValidationError) as error:
        review.save(payload(review, {'A02': annotation(boxes={'shared': [box]})}))
    assert error.value.entry_id == 'A02'
    assert not review.answers_path.exists()


def test_cross_image_binding_rejected_but_empty_overrides_clear(review):
    with pytest.raises(EntryValidationError, match='本项以外'):
        review.save(payload(review, {'A02': annotation(boxes={'other': [[0, 0, 1, 1]]})}))
    saved = review.save(payload(review, {'A02': annotation(boxes={'shared': []})}))
    assert saved['answers']['A02']['boxes'] == {'shared': []}


def test_draft_empty_quantity_unit_revision_history_and_conflict(review):
    saved = review.save(payload(review, {'A02': annotation()}))
    assert saved['answers']['A02']['quantity'] is None and saved['answers']['A02']['unit'] == ''
    second = copy.deepcopy(saved['answers'])
    second['A02']['notes'] = '  原文空格\n和第二行  '
    review.save(payload(review, second, 1))
    reloaded = ReviewStore(review.directory).read_answers()
    assert reloaded['answers']['A02']['notes'] == second['A02']['notes']
    history = review.answers_path.parent / 'answers.json.history' / '00000001.json'
    assert json.loads(history.read_text()) == saved
    before = review.answers_path.read_bytes()
    with pytest.raises(Conflict):
        review.save(payload(review, {'A02': annotation()}, 1))
    assert before == review.answers_path.read_bytes()


def test_legacy_read_migration_does_not_write_and_cumulative_rounds_not_duplicated(tmp_path):
    seed = make_review(tmp_path)
    seed['candidates'][0]['images'] = [str(tmp_path / 'shared.png')]
    seed['video'] = str(tmp_path / 'private.mov')
    write_json(tmp_path / 'seed.json', seed)
    answer = annotation()
    answer['choice_label'] = '新物品'
    legacy = {'schema_version': 1, 'review_id': seed['review_id'], 'revision': 8, 'answers': {'A02': answer}, 'manual': []}
    write_json(tmp_path / 'answers.json', legacy)
    receipt = {'review_id': seed['review_id'], 'source_revision': 8, 'source_answers': legacy['answers'], 'source_manual': [],
               'status': 'applied', 'created': [{'review_id': 'A02', 'item_id': 'stock-new'}],
               'existing': [], 'ignored': [], 'reshoot': [], 'split_pending': [],
               'rounds': [{'revision': 7, 'created_ids': ['stock-new']}, {'revision': 8, 'created_ids': []}],
               'backup': str(tmp_path / 'private-backup.zip')}
    write_json(tmp_path / 'processing.json', receipt)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    store = ReviewStore(tmp_path)
    assert store.by_id['A01']['images'][0]['photo_id'] == 'shared'
    assert len(store.public_processing()['inventory_results']) == 1
    assert store.pending()['pending'] == []
    assert 'private' not in json.dumps(store.public_processing())
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_processed_changes_plan_update_and_rounds_accumulate_without_touching_annotations(review):
    saved = review.save(payload(review, {'A02': annotation()}))
    first = round_for(saved)
    before = review.answers_path.read_bytes()
    review.append_round(first)
    review.append_round(first)
    assert len(review.read_processing()['rounds']) == 1
    assert review.pending()['pending'] == []
    assert before == review.answers_path.read_bytes()
    changed = copy.deepcopy(saved['answers'])
    changed['A02']['name'] = '修改后的橙色杯'
    second = review.save(payload(review, changed, 1))
    assert review.pending()['pending'][0]['action'] == 'update'
    assert review.pending()['pending'][0]['item_id'] == 'stock-new'
    with pytest.raises(ValueError, match='不能重复新建'):
        review.append_round(round_for(second, 'r2'))
    review.append_round(round_for(second, 'r2', kind='existing'))
    assert len(review.public_processing()['inventory_results']) == 1
    assert review.public_processing()['inventory_results'][0]['kind'] == 'created'
    assert review.pending()['pending'] == []
    with pytest.raises(ValueError, match='不同回执'):
        review.append_round({**first, 'status': 'failed'})
    assert review.read_processing()['rounds'][0]['source_answers'] == first['source_answers']


@pytest.mark.parametrize('kind', ['ignored', 'reshoot', 'failed'])
def test_non_stock_followup_keeps_link_and_actual_receipt(review, kind):
    saved = review.save(payload(review, {'A02': annotation()}))
    review.append_round(round_for(saved))
    followup = round_for(saved, 'followup', kind=kind)
    followup[kind][0].pop('item_id')
    if kind == 'failed':
        followup['status'] = followup[kind][0]['status'] = 'failed'
    review.append_round(followup)
    projected = review.public_processing()
    assert projected['entries'][0]['item_id'] == 'stock-new'
    assert projected['entries'][0]['kind'] == kind
    changed = copy.deepcopy(saved['answers'])
    changed['A02']['notes'] = '再次确认后的更正'
    review.save(payload(review, changed, saved['revision']))
    assert review.pending()['pending'][0]['item_id'] == 'stock-new'
    assert review.pending()['pending'][0]['action'] == 'update'
    assert len(review.public_processing()['inventory_results']) == 1


@pytest.mark.parametrize('prior_kind', [None, 'created', 'existing'])
@pytest.mark.parametrize('kind', ['failed', 'ignored', 'reshoot', 'split_pending'])
def test_non_stock_target_cannot_establish_or_replace_confirmed_identity(review, prior_kind, kind):
    saved = review.save(payload(review, {'A02': annotation()}))
    confirmed_id = 'stock-original' if prior_kind else None
    if prior_kind:
        review.append_round(round_for(saved, kind=prior_kind, item_id=confirmed_id))
    attempted = round_for(saved, 'attempt', kind=kind, item_id='unconfirmed-target')
    attempted[kind][0]['error'] = 'identity rejected; retry after review'
    if kind == 'failed':
        attempted['status'] = attempted[kind][0]['status'] = 'failed'
    review.append_round(attempted)

    projected = review.public_processing()
    entry = projected['entries'][0]
    assert (entry['kind'], entry['item_id']) == (kind, confirmed_id)
    assert entry['error'] == 'identity rejected; retry after review'
    assert [row['item_id'] for row in projected['inventory_results']] == ([confirmed_id] if prior_kind else [])
    # The raw attempt stays in the receipt even though its target is not confirmed.
    assert review.read_processing()['rounds'][-1] == attempted
    if kind == 'failed':
        assert review.pending()['pending'][0]['item_id'] == confirmed_id

    changed = copy.deepcopy(saved['answers'])
    changed['A02']['notes'] = '确认后重试'
    updated = review.save(payload(review, changed, saved['revision']))
    pending = review.pending()['pending'][0]
    assert (pending['action'], pending['item_id']) == ('update' if prior_kind else 'create', confirmed_id)
    # An unconfirmed target must neither redirect an update nor prohibit a first creation.
    review.append_round(round_for(updated, 'retry-success', kind='existing' if prior_kind else 'created',
                                  item_id=confirmed_id or 'stock-retry'))
    assert review.pending()['pending'] == []


def test_user_new_overrides_suggestion_but_not_processed_identity(review):
    saved = review.save(payload(review, {'A01': annotation()}))
    assert review.pending()['pending'][0]['action'] == 'create'
    review.append_round(round_for(saved, review_id='A01'))
    assert review.pending()['pending'] == []


def test_manual_inherits_photo_not_parent_boxes_and_validates_id(review):
    manual = dict(annotation(boxes={'shared': [[0, 0, .2, .2]]}), id='m-1234', parent_review_id='A02', region='自定义区')
    saved = review.save(payload(review, {}, manual=[manual]))
    assert saved['manual'][0]['boxes']['shared'] == [[0, 0, .2, .2]]
    with pytest.raises(EntryValidationError, match='重复'):
        review.save(payload(review, {}, 1, [manual, manual]))


def test_whitelist_denies_external_symlink_and_read_does_not_discover_unlisted(tmp_path):
    directory = tmp_path / 'review'
    seed = make_review(directory)
    outside = tmp_path / 'outside.png'
    Image.new('RGB', (10, 10)).save(outside)
    (directory / 'escape.png').symlink_to(outside)
    seed['candidates'][0]['images'] = [{'path': 'escape.png'}]
    write_json(directory / 'seed.json', seed)
    before = (directory / 'seed.json').read_bytes()
    store = ReviewStore(directory)
    image = store.by_id['A01']['images'][0]
    assert image['url'] is None and image['unavailable'] == '照片不在媒体白名单内'
    assert outside.resolve() not in store.media.values()
    assert str(outside) not in json.dumps(store.published)
    assert (directory / 'seed.json').read_bytes() == before
    assert not (directory / 'answers.json').exists()


def test_partial_unavailable_photos_and_split_source_do_not_rewrite_files(tmp_path):
    directory = tmp_path / 'review'
    seed = make_review(directory)
    (directory / 'notes.txt').write_text('not a photo', encoding='utf-8')
    seed['candidates'][1]['images'] = [
        {'photo_id': 'shared', 'boxes': [[.6, .3, .3, .5]]},
        {'path': 'missing.png'},
        {'path': 'notes.txt'},
    ]
    seed['candidates'].append({
        'review_id': 'A05', 'name': '拆出的盖', 'region': '桌面',
        'parent_review_id': 'A02', 'images': [{'photo_id': 'other'}],
    })
    write_json(directory / 'seed.json', seed)
    answers = {'schema_version': 2, 'review_id': seed['review_id'], 'revision': 1,
               'answers': {'A02': annotation()}, 'manual': []}
    write_json(directory / 'answers.json', answers)
    before = {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}
    store = ReviewStore(directory)
    images = store.by_id['A02']['images']
    assert images[0]['url'] and 'unavailable' not in images[0]
    assert images[1]['url'] is None and images[1]['unavailable'] == '照片文件不存在'
    assert images[2]['url'] is None and images[2]['unavailable'] == '照片格式不支持'
    assert store.by_id['A05']['parent_review_id'] == 'A02'
    assert 'parent_review_id' not in store.by_id['A01']
    assert {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()} == before


@pytest.mark.parametrize('parent,reason,hidden', [
    ({'path': '/secret/photo.png'}, '不是字符串', '/secret/photo.png'),
    ('', None, None),
    (None, None, None),
    ('no-such', '不在这份 seed 中', 'no-such'),
    ('A01', '不能指向自己', None),
])
def test_invalid_split_source_still_starts_without_rewriting_annotations(tmp_path, parent, reason, hidden, capsys):
    directory = tmp_path / 'review'
    seed = make_review(directory)
    seed['candidates'][0]['parent_review_id'] = parent
    write_json(directory / 'seed.json', seed)
    answers = {'schema_version': 2, 'review_id': seed['review_id'], 'revision': 3,
               'answers': {'A02': annotation()}, 'manual': []}
    write_json(directory / 'answers.json', answers)
    processing = directory / 'processing.json'
    processing.write_bytes(b'{"keep":"processing-bytes"}\n')
    before = (directory / 'answers.json').read_bytes(), processing.read_bytes(), (directory / 'seed.json').read_bytes()
    store = ReviewStore(directory)
    assert 'parent_review_id' not in store.by_id['A01']
    assert store.by_id['A02']['review_id'] == 'A02'
    err = capsys.readouterr().err
    if reason:
        assert f'警告：A01 的拆分来源{reason}' in err
    else:
        assert '警告' not in err
    if hidden:
        assert hidden not in err
    assert ((directory / 'answers.json').read_bytes(), processing.read_bytes(), (directory / 'seed.json').read_bytes()) == before


def test_seed_removal_cannot_silently_erase_existing_answer(review):
    review.save(payload(review, {'A02': annotation()}))
    seed = json.loads(review.seed_path.read_text())
    seed['candidates'] = [c for c in seed['candidates'] if c['review_id'] != 'A02']
    write_json(review.seed_path, seed)
    before = review.answers_path.read_bytes()
    with pytest.raises(ValueError, match='缺少已标注候选'):
        ReviewStore(review.directory)
    assert before == review.answers_path.read_bytes()


def test_http_concurrent_save_origin_guard_and_exif_transposition(review, httpx_allowed_hosts):
    httpx_allowed_hosts.add("127.0.0.1")
    # A 2x3 encoded image with EXIF orientation 6 displays as 3x2.
    photo = Image.new('RGB', (20, 30))
    exif = Image.Exif(); exif[274] = 6
    photo.save(review.directory / 'rotated.jpg', exif=exif)
    review.register_photo(str(review.directory / 'rotated.jpg'), 'rotated')
    server = make_server(review)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    def post(headers=None):
        return httpx.post(base + '/api/answers', json=payload(review, {'A02': annotation()}),
                          headers=headers or {'Origin': base, 'Content-Type': 'application/json', 'X-Review-Client': 'inventory-review'}).status_code

    try:
        assert post({'Origin': 'https://foreign.example', 'Content-Type': 'application/json'}) == 403
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(lambda _: post(), range(2))) == [200, 409]
        response = httpx.get(base + '/media/rotated')
        displayed = Image.open(io.BytesIO(response.content))
        assert displayed.size == (30, 20) and not displayed.getexif()
        assert httpx.get(base + '/api/seed', headers={'Host': 'evil.example'}).status_code == 403

    finally:
        server.shutdown(); server.server_close(); thread.join()


def test_corrupt_optional_receipt_does_not_prevent_annotation_recovery(review):
    saved = review.save(payload(review, {'A02': annotation()}))
    review.processing_path.write_text('{broken')
    before = review.answers_path.read_bytes()
    reloaded = ReviewStore(review.directory)
    assert reloaded.read_answers() == saved
    with pytest.raises(ValueError):
        reloaded.public_processing()
    assert reloaded.answers_path.read_bytes() == before


def test_mismatched_and_future_answer_formats_fail_closed(review):
    for version in [3, None]:
        write_json(review.answers_path, {'schema_version':version, 'review_id':review.review_id, 'revision':1, 'answers':{}, 'manual':[]})
        before = review.answers_path.read_bytes()
        with pytest.raises(ValueError):
            ReviewStore(review.directory)
        assert review.answers_path.read_bytes() == before


def test_missing_manual_parent_rejects_restart_without_changing_saved_split(review):
    manual = dict(annotation(), id='m-split', parent_review_id='A02', region='桌面')
    review.save(payload(review, {}, manual=[manual]))
    before = review.answers_path.read_bytes()
    seed = json.loads(review.seed_path.read_text())
    seed['candidates'] = [row for row in seed['candidates'] if row['review_id'] != 'A02']
    write_json(review.seed_path, seed)
    with pytest.raises(ValueError, match='m-split.*A02.*恢复来源'):
        ReviewStore(review.directory)
    assert review.answers_path.read_bytes() == before
    # A standalone manual item has no source to restore.
    saved = json.loads(before)
    saved['manual'][0]['parent_review_id'] = ''
    write_json(review.answers_path, saved)
    assert ReviewStore(review.directory).read_answers()['manual'][0]['name'] == manual['name']


@pytest.mark.parametrize('version', [3, 0, None, '2', True])
def test_unknown_processing_version_cannot_replan_or_append_over_existing_links(review, version):
    saved = review.save(payload(review, {'A02': annotation()}))
    original = {'schema_version': version, 'review_id': review.review_id, 'rounds': [round_for(saved)]}
    write_json(review.processing_path, original)
    before = review.processing_path.read_bytes(), review.answers_path.read_bytes()
    reopened = ReviewStore(review.directory)
    for operation in (reopened.read_processing, reopened.public_processing, reopened.pending,
                      lambda: reopened.append_round(round_for(saved, 'next-round'))):
        with pytest.raises(ValueError, match='schema_version'):
            operation()
    assert (review.processing_path.read_bytes(), review.answers_path.read_bytes()) == before


@pytest.mark.parametrize('version', ['absent', 1, 2])
def test_supported_processing_formats_keep_known_item_identity(review, version):
    saved = review.save(payload(review, {'A02': annotation()}))
    receipt = round_for(saved)
    if version == 2:
        receipt = {'review_id': review.review_id, 'schema_version': 2, 'rounds': [receipt]}
    else:
        receipt['review_id'] = review.review_id
        if version != 'absent':
            receipt['schema_version'] = version
    write_json(review.processing_path, receipt)
    before = review.processing_path.read_bytes()
    assert review.pending()['pending'] == []
    assert review.public_processing()['inventory_results'][0]['item_id'] == 'stock-new'
    assert review.processing_path.read_bytes() == before


@pytest.mark.parametrize('kind', ['created', 'existing'])
def test_failed_round_keeps_each_successful_item_and_blocks_duplicate_create(review, kind):
    saved = review.save(payload(review, {'A02': annotation(), 'A03': annotation()}))
    receipt = round_for(saved, kind=kind)
    receipt['status'] = 'failed'
    receipt[kind].append({'review_id': 'A03', 'item_id': 'unsuccessful-id', 'status': 'failed'})
    write_json(review.processing_path, {'schema_version': 2, 'review_id': review.review_id, 'rounds': [receipt]})
    projected = review.public_processing()
    assert [(r['review_id'], r['item_id']) for r in projected['entries']] == [('A02', 'stock-new')]
    assert [(r['review_id'], r['item_id']) for r in projected['inventory_results']] == [('A02', 'stock-new')]
    assert [r['review_id'] for r in review.pending()['pending']] == ['A03']
    changes = copy.deepcopy(saved['answers'])
    changes['A02']['notes'] = '已知入库后的更正'
    updated = review.save(payload(review, changes, saved['revision']))
    pending = next(r for r in review.pending()['pending'] if r['review_id'] == 'A02')
    assert (pending['action'], pending['item_id']) == ('update', 'stock-new')
    with pytest.raises(ValueError, match='不能重复新建'):
        review.append_round(round_for(updated, 'retry-create'))


@pytest.mark.parametrize('already_answered', [False, True])
def test_documented_agent_box_update_preserves_seed_defaults_and_existing_answers(tmp_path, monkeypatch, already_answered):
    """Execute the documented recipe against the real store, without network."""
    from pathlib import Path
    import urllib.request
    seed = make_review(tmp_path)
    seed['photos'][0]['id'] = 'photo-01'
    for row in seed['candidates']:
        for image in row['images']:
            if image['photo_id'] == 'shared':
                image['photo_id'] = 'photo-01'
    candidate = seed['candidates'][1]
    candidate.update(review_id='C02', model='MODEL-42', category='收纳用品', location_id='desk',
                     precision='estimate', quantity=2.5, unit='盒', notes='种子原始备注')
    write_json(tmp_path / 'seed.json', seed)
    store = ReviewStore(tmp_path)
    expected = {k: candidate[k] for k in ('name', 'model', 'category', 'location_id', 'precision', 'quantity', 'unit', 'notes')}
    if already_answered:
        expected.update(name='用户改名', model='', notes='用户备注', choice='reshoot')
        store.save(payload(store, {'C02': expected}))
    def local_response(request):
        if isinstance(request, str):
            result = store.published if request.endswith('/api/seed') else store.read_answers()
        else:
            result = store.save(json.loads(request.data))
        return io.BytesIO(json.dumps(result).encode())
    monkeypatch.setattr(urllib.request, 'urlopen', local_response)
    reference = Path(__file__).resolve().parents[1] / '.agents/skills/inventory-bulk-intake/references/review-format.md'
    example = reference.read_text().split('```python\n', 1)[1].split('\n```', 1)[0]
    exec(compile(example, str(reference), 'exec'), {})
    actual = store.read_answers()['answers']['C02']
    assert all(actual[key] == value for key, value in expected.items())
    assert actual['choice'] == ('reshoot' if already_answered else '')
    assert actual['boxes'] == {'photo-01': [[.6, .2, .2, .5]]}
