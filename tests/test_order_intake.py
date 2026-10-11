"""Order-list screen recordings: frame coverage, dedupe, and read-only inventory match.

The deterministic path replays recorded model text. It does not call a live model.
"""
import io
import json
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app import create_app
from inventory_mcp import InventoryClient
from scripts.order_intake import extract, match
from scripts.order_intake.frames import estimate_dy, integrate, pick_indices, plan_frames, stride_px
from scripts.order_intake.orders import dedupe, identity, norm_amount, render_markdown, row_from_model
from scripts.order_intake.synth_order_video import (
    CATALOG, PLATFORM_COLOR, WIDTH, build, load_fonts, offset_at, paint_canvas, paint_chrome)

FIXTURES = Path(__file__).parent / 'fixtures' / 'order_intake'
H = {'X-Inventory-Client': 'web'}


def pen(**overrides):
    row = {'platform': '淘宝', 'shop': '云栖文具店', 'title': '雾蓝中性笔 0.5mm', 'sku': '黑色 12支装',
           'quantity': 2, 'amount': '19.90', 'ordered_at': '2026-01-12', 'status': '交易成功', 'frames': [1]}
    row.update(overrides)
    return row


def test_still_recording_keeps_one_frame():
    assert pick_indices([0, 0, 0, 1, -1, 0], 280) == [0]


def test_scroll_stride_stays_inside_one_card():
    height = 320
    stride = stride_px(height)
    shifts = [0] + [6] * 90
    picked = pick_indices(shifts, height)
    offsets = [0]
    for dy in shifts[1:]:
        offsets.append(offsets[-1] + dy)
    assert picked[0] == 0
    assert picked[-1] == len(shifts) - 1
    for left, right in zip(picked, picked[1:]):
        gap = abs(offsets[right] - offsets[left])
        if right > left + 1:
            assert gap <= stride


def test_estimate_dy_follows_vertical_scroll():
    prev = [tuple([(i * 17 + 3) % 251, (i * 13 + 1) % 251]) for i in range(70)]
    down = prev[5:] + [tuple([9, 9])] * 5
    up = [tuple([4, 4])] * 4 + prev[:-4]
    assert estimate_dy(prev, down, 12) == 5
    assert estimate_dy(prev, up, 12) == -4


def test_amount_and_blank_title():
    assert norm_amount('实付 ¥19.9') == '19.90'
    assert norm_amount('') == ''
    assert row_from_model({'title': '  '}, 1) is None


def test_dedupe_merges_repeat_frames_and_keeps_repeat_purchases():
    again = pen(frames=[2], ordered_at='', amount='')
    later = pen(frames=[3], ordered_at='2026-05-01', amount='19.90')
    merged = dedupe([pen(), again, later])
    assert [order['frames'] for order in merged] == [[1, 2], [3]]
    assert merged[0]['ordered_at'] == '2026-01-12'
    assert merged[0]['amount'] == '19.90'
    assert merged[1]['ordered_at'] == '2026-05-01'


def test_same_frame_rows_stay_separate_when_a_later_frame_has_one():
    row = pen(quantity=1, ordered_at='', sku='黑色', amount='9.90')
    assert len(dedupe([dict(row), dict(row)])) == 2
    merged = dedupe([dict(row), dict(row), dict(row, frames=[2])])
    assert sorted(order['frames'] for order in merged) == [[1], [1, 2]]
    assert [order['quantity'] for order in merged] == [1, 1]
    assert not any(order['possible_duplicate'] for order in merged)


def test_blank_identity_fields_do_not_merge():
    for other in (pen(shop='', frames=[2]), pen(platform='', frames=[2]),
                  pen(sku='', frames=[2]), pen(status='', frames=[2])):
        rows = dedupe([pen(), other])
        assert len(rows) == 2
        assert all(row['possible_duplicate'] for row in rows)
    assert '可能重复' in render_markdown(dedupe([pen(), pen(sku='', frames=[2])]), 2)
    distinct = dedupe([pen(), pen(status='已退款', frames=[2])])
    assert len(distinct) == 2
    assert not any(row['possible_duplicate'] for row in distinct)


def test_time_strings_are_compared_as_written():
    assert len(dedupe([pen(ordered_at='03-20'), pen(ordered_at='04-02', frames=[2])])) == 2
    assert len(dedupe([pen(ordered_at='昨天'), pen(ordered_at='前天', frames=[2])])) == 2
    morning = row_from_model({**pen(), 'ordered_at': '2026-03-20 10:00'}, 1)
    evening = row_from_model({**pen(), 'ordered_at': '2026-03-20 18:30'}, 2)
    assert morning['ordered_at'] == '2026-03-20 10:00'
    assert evening['ordered_at'] == '2026-03-20 18:30'
    assert len(dedupe([morning, evening])) == 2
    filled = dedupe([pen(ordered_at=''), pen(ordered_at='03-20', frames=[2])])
    assert len(filled) == 1 and filled[0]['ordered_at'] == '03-20'


def test_reverse_scroll_keeps_the_deepest_frame():
    height = 320
    stride = stride_px(height)
    shifts = [0] + [5] * 100 + [-5] * 30
    offsets = integrate(shifts)
    deepest = max(range(len(offsets)), key=lambda i: offsets[i])
    picked = pick_indices(shifts, height)
    assert offsets[deepest] == 500
    assert deepest in picked
    card_top = offsets[deepest] + stride - 1
    assert any(offsets[i] <= card_top <= offsets[i] + stride for i in picked)
    for left, right in zip(picked, picked[1:]):
        if right > left + 1:
            assert abs(offsets[right] - offsets[left]) <= stride


def test_platform_can_be_shown_only_in_the_header():
    fonts = load_fonts()
    order = {'platform': '拼多多', 'shop': '山茶日用', 'title': '无香抽纸 24包', 'sku': '无香',
             'quantity': 1, 'amount': '32.00', 'ordered_at': '2026-04-02', 'status': '交易成功'}
    plain, cards = paint_canvas(fonts, [order], show_badge=False)
    badged, _ = paint_canvas(fonts, [order], show_badge=True)
    color = PLATFORM_COLOR['拼多多']
    box = cards[0]
    def colors(image):
        return set(image.get_flattened_data())

    body = plain.crop((12, box['y0'], WIDTH - 12, box['y1']))
    marked = badged.crop((12, box['y0'], WIDTH - 12, box['y1']))
    assert color not in colors(body)
    assert color in colors(marked)
    header = paint_chrome(fonts, '拼多多')
    assert header != paint_chrome(fonts)
    assert color in colors(header)
    assert '顶栏' in extract.SYSTEM and '判断不了' in extract.SYSTEM


def test_refund_and_shop_name_do_not_share_a_group():
    cable = {'platform': '京东', 'shop': '北桥数码', 'title': 'USB-C 数据线 1米', 'sku': '黑色',
             'quantity': 3, 'amount': '15.80', 'ordered_at': '2026-03-20', 'status': '已退款'}
    member_shop = {'platform': '天猫', 'shop': '星澜会员店', 'title': '棉麻收纳盒', 'sku': '大号',
                   'quantity': 1, 'amount': '23.50', 'ordered_at': '2026-02-18', 'status': '待收货'}
    items = [
        {'id': 'cable', 'name': 'USB-C 数据线', 'model': '1米'},
        {'id': 'box', 'name': '棉麻收纳盒', 'model': ''},
        {'id': 'pen', 'name': '雾蓝中性笔', 'model': '0.5mm'},
        {'id': 'blank', 'name': '待识别物品', 'model': ''},
        {'id': 'lamp', 'name': '阅读台灯', 'model': 'LED'},
    ]
    grouped = match.match_orders([cable, member_shop, pen()], items)
    assert [row['title'] for row in grouped['non_physical']] == ['USB-C 数据线 1米']
    assert grouped['non_physical'][0]['matches'][0]['id'] == 'cable'
    assert [row['title'] for row in grouped['in_inventory']] == ['棉麻收纳盒', '雾蓝中性笔 0.5mm']
    assert grouped['missing'] == []
    assert all(item['id'] != 'blank' for row in grouped['in_inventory'] for item in row['matches'])
    crowded = [{'id': f'extra-{n}', 'name': '雾蓝中性笔', 'model': ''} for n in range(4)]
    physical = match.match_orders([pen()], crowded)
    assert [item['id'] for item in physical['in_inventory'][0]['matches']] == ['extra-0', 'extra-1', 'extra-2']


def test_synth_frames_cover_every_order(tmp_path):
    video = tmp_path / 'orders.mp4'
    spec = build(video)
    plan = plan_frames(video)
    view_h = spec['view_height']
    scale = plan['analysis_height'] / spec['height']
    assert abs(plan['frames'][-1]['scroll_px'] - spec['max_offset'] * scale) <= 8
    assert 1 < len(plan['frames']) < len(spec['orders'])
    assert len(list(FIXTURES.glob('frame_*.txt'))) == len(plan['frames'])
    for order in spec['orders']:
        visible = [frame['index'] for frame in plan['frames']
                   if offset_at(frame['t'], spec) <= order['y0'] <= order['y1'] <= offset_at(frame['t'], spec) + view_h]
        assert visible, order['title']


def test_reuse_replays_saved_responses_without_calling_the_model(tmp_path, monkeypatch):
    video = tmp_path / 'orders.mp4'
    build(video)
    out = tmp_path / 'out'
    count = len(plan_frames(video)['frames'])
    (out / 'responses').mkdir(parents=True)
    for index in range(1, count + 1):
        (out / 'responses' / f'frame_{index:03d}.txt').write_text('{"orders":[]}')
    (out / 'responses' / 'frame_001.txt').write_text(json.dumps({'orders': [pen(frames=[9])]}, ensure_ascii=False))

    def boom(*args, **kwargs):
        raise AssertionError('model called')

    monkeypatch.setattr(extract.claude_api, 'call', boom)
    payload = extract.extract(video, out, reuse=True)
    assert payload['frames_sent'] == count
    assert [identity(order) for order in payload['orders']] == [identity(pen())]
    assert '雾蓝中性笔' in (out / 'orders.md').read_text()
    (out / 'responses' / f'frame_{count:03d}.txt').unlink()
    with pytest.raises(SystemExit, match='没有可重放'):
        extract.extract(video, out, reuse=True)


def test_recorded_model_output_matches_the_synth_answer():
    paths = sorted(FIXTURES.glob('frame_*.txt'))
    assert paths, '缺少录制的模型输出 fixture'
    rows = []
    for index, path in enumerate(paths, 1):
        rows.extend(extract.parse_response(path.read_text(), index))
    got = sorted(identity(order) for order in dedupe(rows))
    expected = sorted(identity(order) for order in CATALOG)
    assert got == expected
    items = [
        {'id': 'pen', 'name': '雾蓝中性笔', 'model': '0.5mm'},
        {'id': 'tissue', 'name': '无香抽纸', 'model': ''},
        {'id': 'cable', 'name': 'USB-C 数据线', 'model': '1米'},
        {'id': 'lamp', 'name': '阅读台灯', 'model': 'LED'},
    ]
    grouped = match.match_orders(dedupe(rows), items)
    assert {order['title'] for order in grouped['in_inventory']} == {'雾蓝中性笔 0.5mm', '无香抽纸 24包'}
    assert {order['title'] for order in grouped['non_physical']} == {'超级会员年卡', '手机话费充值 50元', 'USB-C 数据线 1米'}
    assert {order['title'] for order in grouped['missing']} == {'便携蓝牙耳机 MiniBud', '棉麻收纳盒', '横线笔记本 A5'}
    assert '可能已入库' in match.render_markdown(grouped)
    assert '库存里没有' in match.render_markdown(grouped)
    assert '非实物或已退款' in match.render_markdown(grouped)


def test_match_refuses_production_port_before_connecting(tmp_path, monkeypatch):
    (tmp_path / 'orders.json').write_text(json.dumps({'orders': []}))
    monkeypatch.setattr(match, 'configuration', lambda checkout=None: ('http://127.0.0.1:8765', tmp_path))

    def explode(*args, **kwargs):
        raise AssertionError('should not connect')

    monkeypatch.setattr(match, 'InventoryClient', explode)
    monkeypatch.setattr(sys, 'argv', ['match.py', str(tmp_path)])
    with pytest.raises(SystemExit, match='8765'):
        match.main()


def test_match_main_only_gets_items(tmp_path, monkeypatch):
    (tmp_path / 'orders.json').write_text(json.dumps({'orders': [pen(), {
        'platform': '京东', 'shop': '北桥数码', 'title': '便携蓝牙耳机 MiniBud', 'sku': '白色',
        'quantity': 1, 'amount': '89.00', 'ordered_at': '2026-02-03', 'status': '已完成', 'frames': [2]}]}))

    class Spy:
        def __init__(self):
            self.calls = []

        def json(self, method, path, **kwargs):
            self.calls.append((method, path))
            return [{'id': 'pen', 'name': '雾蓝中性笔', 'model': '0.5mm'}]

        def close(self):
            self.closed = True

    spy = Spy()
    monkeypatch.setattr(match, 'configuration', lambda checkout=None: ('http://127.0.0.1:8799', tmp_path))
    monkeypatch.setattr(match, 'InventoryClient', lambda url, data: spy)
    monkeypatch.setattr(sys, 'argv', ['match.py', str(tmp_path)])
    match.main()
    assert spy.calls == [('GET', '/api/items')]
    assert spy.closed
    text = (tmp_path / 'matches.md').read_text()
    assert '可能已入库' in text and '库存里没有' in text and '非实物或已退款' in text
    saved = json.loads((tmp_path / 'matches.json').read_text())
    assert saved['url'] == 'http://127.0.0.1:8799'
    assert saved['groups']['in_inventory'][0]['matches'][0]['id'] == 'pen'
    assert saved['groups']['missing'][0]['title'] == '便携蓝牙耳机 MiniBud'


def test_match_reads_items_through_inventory_client(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test')
    browser = app.test_client()
    browser.post('/api/login', json={'password': 'test'}, headers=H)
    location = str(uuid.uuid4())
    browser.post('/api/locations', json={'id': location, 'name': '抽屉', 'code': 'D1'}, headers=H)
    image = io.BytesIO()
    Image.new('RGB', (20, 20), 'white').save(image, 'JPEG')
    photo = browser.post('/api/photos', data={'photo': (io.BytesIO(image.getvalue()), 'p.jpg')}, headers=H).json['id']
    while app.run_photo_job():
        pass
    created = browser.post('/api/items', json={
        'id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()), 'name': '雾蓝中性笔', 'model': '0.5mm',
        'location_id': location, 'photos': [photo], 'identity': 'confirmed', 'precision': 'exact', 'quantity': 2,
        'unit': '支'}, headers=H)
    assert created.status_code == 201
    client = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    try:
        items = match.load_items(client)
    finally:
        client.close()
    grouped = match.match_orders([pen()], items)
    assert grouped['in_inventory'][0]['matches'][0]['name'] == '雾蓝中性笔'
    assert app.test_client().get('/api/items').status_code == 401
