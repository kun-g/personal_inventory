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


def test_failed_followup_keeps_link_and_actual_receipt(review):
    saved = review.save(payload(review, {'A02': annotation()}))
    review.append_round(round_for(saved))
    failed = round_for(saved, 'failure', kind='failed')
    failed['status'] = 'failed'
    failed['failed'][0].pop('item_id')
    review.append_round(failed)
    assert review.pending()['pending'][0]['item_id'] == 'stock-new'
    assert review.pending()['pending'][0]['action'] == 'update'
    assert len(review.public_processing()['inventory_results']) == 1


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
    store = ReviewStore(directory)
    assert store.by_id['A01']['images'][0]['url'] is None
    assert outside.resolve() not in store.media.values()
    assert str(outside) not in json.dumps(store.published)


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
