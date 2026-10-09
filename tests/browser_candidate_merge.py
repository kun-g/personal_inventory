"""390px merge/undo and lost-response retry using synthetic temporary inventory."""
import os
import json
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H, uid
from test_candidate_merge import setup, attrs, upload
from test_candidate_merge_regressions import merge_next

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='merge-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'merge-test'})
    loc = client.post('/api/locations', headers=H, json=dict(id=uid(), code='A01', name='合成盒')).json
    item, batch = setup(client, loc['id'], item_photos=8)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}')
            page.locator('#password').fill('merge-test')
            page.locator('#login-form button').click()
            page.locator('[data-review-open]').click()
            expect(page.locator('#review-duplicates')).to_contain_text('疑似重复：Apple Watch Ultra')
            page.locator('#review-notes').fill('这是同一只手表的新角度')
            page.locator('[data-merge-target]').click()
            expect(page.locator('#merge-photo-count')).to_have_text('已选 9 / 8 张')
            expect(page.locator('#review-detail')).to_contain_text('包括序列号')
            page.locator('#merge-mode').select_option('same_item')
            expect(page.locator('#confirm-candidate-merge')).to_be_disabled()
            page.locator('[data-merge-photo]').first.uncheck()
            expect(page.locator('#confirm-candidate-merge')).to_be_enabled()
            expect(page.locator('#merge-quantity')).to_have_text('3 件')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            artifacts = Path(__file__).resolve().parents[1] / 'artifacts'
            artifacts.mkdir(exist_ok=True)
            page.screenshot(path=str(artifacts / 'issue17-merge-mobile.png'), full_page=True)
            discarded = []
            def lose_response(route):
                if route.request.method == 'POST' and not discarded:
                    response = route.fetch()
                    assert response.status == 200
                    discarded.append(True)
                    route.abort()
                else:
                    route.continue_()
            page.route('**/api/batches/*/merge', lose_response)
            page.locator('#confirm-candidate-merge').click()
            expect(page.locator('#review-detail-status')).to_contain_text('连接中断')
            page.locator('#confirm-candidate-merge').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            assert len(client.get('/api/items').json) == 1
            merged = client.get(f"/api/items/{item['id']}").json
            assert merged['quantity'] == 3 and len(merged['photos']) == 8
            assert merged['notes'] == '这是同一只手表的新角度'
            page.locator('#review-existing').click()
            page.locator('[data-undo-merge]').click()
            expect(page.locator('[data-undo-merge]')).to_have_count(0)
            assert client.get(f"/api/items/{item['id']}").json['photos'] == item['photos']
            # Reusing an existing photo remains guarded after dismissing the hint.
            current = client.get(f"/api/items/{item['id']}").json
            updated = client.put(f"/api/items/{item['id']}", headers=H, json={
                **current, 'photos': current['photos'][:7] + batch['candidates'][0]['photos'],
                'operation_id': uid(), 'reason': '合成已关联照片'})
            assert updated.status_code == 200, updated.json
            page.locator('#review-refresh').click()
            page.locator('#review-all').click()
            expect(page.locator('[data-review-open]')).to_have_count(1)
            expect(page.locator('#batch-list')).to_contain_text('照片已关联，需核对关系')
            page.locator('[data-review-open]').click()
            page.locator('#review-not-same').click()
            page.locator('#review-form button[type=submit]').click()
            expect(page.locator('#review-detail-status')).to_contain_text('照片已关联库存')
            assert len(client.get('/api/items').json) == 1
            page.locator('#review-separate').click()
            page.locator('#review-form button[type=submit]').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            assert len(client.get('/api/items').json) == 2
            # Each merge must retain its own visible undo even for the same target.
            def new_batch(seed, count):
                photo = upload(client, seed)
                b = client.post('/api/batches', headers=H, json=dict(id=uid(), photos=[photo], location_id=loc['id'])).json
                b = client.post(f"/api/batches/{b['id']}/manual", headers=H).json
                row = {**b['candidates'][0], **{k: item[k] for k in ('name', 'model', 'category', 'condition', 'unit', 'precision')}}
                row.update(quantity=2, attributes=attrs(color='蓝色'))
                b['candidates'] = [{**row, 'id': row['id'] if i == 0 else uid(), 'attributes': attrs(color='蓝色' if i == 0 else '红色')} for i in range(count)]
                with app.app_context():
                    conn = app.db()
                    conn.execute('UPDATE batches SET candidates=? WHERE id=?', (json.dumps(b['candidates']), b['id']))
                    conn.commit()
                return b
            for cross_batch in (False, True):
                first_batch = new_batch(21 if cross_batch else 20, 1 if cross_batch else 2)
                if cross_batch:
                    second_batch = new_batch(22, 1)
                    pair = [(first_batch, first_batch['candidates'][0]), (second_batch, second_batch['candidates'][0])]
                else:
                    pair = [(first_batch, row) for row in first_batch['candidates']]
                original_quantity = client.get(f"/api/items/{item['id']}").json['quantity']
                merges = []
                for b, r in pair:
                    current = client.get(f"/api/items/{item['id']}").json
                    version = client.get(f"/api/items/{item['id']}/attributes").json['version']
                    merges.append(merge_next(client, b, current, r, version))
                page.locator('#review-refresh').click()
                page.locator('#review-existing').click()
                for result in merges:
                    expect(page.locator(f'[data-undo-merge="{result["merge_id"]}"]')).to_have_count(1)
                for result in reversed(merges):
                    button = page.locator(f'[data-undo-merge="{result["merge_id"]}"]')
                    button.click()
                    expect(button).to_have_count(0)
                assert client.get(f"/api/items/{item['id']}").json['quantity'] == original_quantity
            assert not errors, errors
            browser.close()
            print('PASS: duplicates, 9→8 photo selection, edited candidate, same-item quantity, lost response/retry, undo, linked-photo dismiss guard, same/cross-batch sequential undo, separate item, 390px')
    finally:
        server.shutdown()
