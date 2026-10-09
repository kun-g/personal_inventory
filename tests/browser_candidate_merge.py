"""390px merge/undo and lost-response retry using synthetic temporary inventory."""
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H, uid
from test_candidate_merge import setup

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
            page.locator('#review-all').click()
            expect(page.locator('[data-review-open]')).to_have_count(1)
            page.locator('[data-review-open]').click()
            page.locator('#review-not-same').click()
            page.locator('#review-form button[type=submit]').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            assert len(client.get('/api/items').json) == 2
            assert not errors, errors
            browser.close()
            print('PASS: duplicates, 9→8 photo selection, edited candidate, same-item quantity, lost response/retry, undo, separate item, 390px')
    finally:
        server.shutdown()
