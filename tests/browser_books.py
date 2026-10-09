"""ISBN candidates, explicit selection and lost-response retry on temporary data."""
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
import book_lookup
from test_app import H, uid
from test_book_isbn import book, ol_data, ISBN

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='browser-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'browser-test'})
    location = client.post('/api/locations', headers=H, json=dict(id=uid(), code='A01', name='测试书架')).json
    item = book(client, location['id'])
    other = book(client, location['id'], name='普通测试物品', category='配饰')
    book_lookup.fetch_json = lambda url: ol_data()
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
            page.locator('#password').fill('browser-test')
            page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()
            page.locator('nav [data-view=find]').click()
            page.locator(f'#inventory-grid [data-item="{other["id"]}"]').click()
            expect(page.locator('#book-panel')).not_to_be_visible()
            page.locator('#close-detail').click()
            page.locator(f'#inventory-grid [data-item="{item["id"]}"]').click()
            page.locator('#book-toggle').click()
            page.locator('#book-isbn').fill('9787111636152')
            page.locator('#book-query').click()
            expect(page.locator('#book-result')).to_contain_text('校验位错误')
            page.locator('#book-isbn').fill(ISBN)
            page.locator('#book-query').click()
            expect(page.locator('#book-result')).to_contain_text('有效竞品分析')
            expect(page.locator('#book-result')).to_contain_text('书目资料 · 待核对')
            assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0
            for key in ('publisher', 'published_year'):
                page.locator(f'[data-book-field="{key}"]').uncheck()
            discarded = []
            def lose_first(route):
                response = route.fetch()
                if not discarded:
                    assert response.status == 200
                    discarded.append(True)
                    route.abort()
                else:
                    route.fulfill(response=response)
            page.route('**/book-lookup/apply', lose_first)
            page.locator('[data-book-apply="0"]').click()
            expect(page.locator('#book-save-status')).to_contain_text('连接中断')
            page.locator('[data-book-apply="0"]').click()
            expect(page.locator('#book-result')).to_have_text('书籍属性已保存')
            attributes = client.get(f'/api/items/{item["id"]}/attributes').json
            assert set(attributes['document']['parameters']) == {'isbn', 'author', 'title'}
            assert len(attributes['history']) == 1
            expect(page.locator('[data-attribute-key="author"]')).to_have_value('张在旺')
            expect(page.locator('#edit-name')).to_have_value('原书名')
            for width in (390, 1365):
                page.set_viewport_size({'width': width, 'height': 844})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                assert page.locator('#detail-dialog').evaluate('(node) => node.scrollWidth <= node.clientWidth')
            assert not errors, errors
            browser.close()
            print('PASS: book-only entry, ISBN error, candidate review, selected attributes, lost-response retry, unchanged item, mobile/desktop layout')
    finally:
        server.shutdown()
