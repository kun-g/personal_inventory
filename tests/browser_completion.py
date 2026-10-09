"""Completion entry and saved-photo reevaluation, using synthetic temporary data."""
import io
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from inventory.items.completion import normalize_assessments
from test_app import H, uid, payload

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='browser-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'browser-test'})
    loc = client.post('/api/locations', headers=H, json=dict(id=uid(), code='A01', name='合成衣柜')).json
    record = client.post('/api/items', headers=H, json={**payload(client, loc['id']),
        'name': '测试卫衣', 'identity': 'confirmed', 'category': '衣物/上装'}).json
    def recognizer(paths):
        return dict(name='测试卫衣', category='衣物/上装', model='', evidence='', uses='', uncertainty='', confidence='medium',
            photo_assessments=normalize_assessments([{'index': n, 'angles': ['front', 'label'], 'issues': [], 'showcase_ok': True}
                for n in range(1, len(paths) + 1)], [p.name for p in paths]))
    app.config['RECOGNIZER'] = recognizer
    image = io.BytesIO()
    Image.new('RGB', (80, 80), 'blue').save(image, 'PNG')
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
            page.locator('nav [data-view=find]').click()
            expect(page.locator('#inventory-grid')).not_to_contain_text('可补全')
            page.locator(f'#inventory-grid [data-item="{record["id"]}"]').click()
            expect(page.locator('#completion-panel')).not_to_have_attribute('open', '')
            # Collapsed panels make no completion requests; opening performs the read.
            page.locator('#completion-panel summary').click()
            size = page.locator('#completion-result button').filter(has_text='补充尺码')
            size.click()
            expect(page.locator('[data-attribute-key=size]')).to_be_focused()
            page.locator('[data-attribute-key=size]').fill('M')
            page.locator('#save-attributes').click()
            expect(size).to_have_count(0)
            expect(page.locator('#completion-result')).to_contain_text('补拍吊牌或洗标')
            with page.expect_file_chooser() as chooser:
                page.locator('#completion-result button').filter(has_text='补拍吊牌或洗标').click()
            chooser.value.set_files({'name': 'label.png', 'mimeType': 'image/png', 'buffer': image.getvalue()})
            expect(page.locator('#edit-photo-status')).to_contain_text('2 / 8')
            page.locator('#edit-save').click()
            expect(page.locator('#completion-result')).to_contain_text('正在重新评估')
            while app.run_photo_job():
                pass
            assert app.run_recognition_job()
            expect(page.locator('#completion-result')).not_to_contain_text('补拍', timeout=10000)
            expect(page.locator('#completion-result')).not_to_contain_text('重新评估')
            expect(page.locator('#completion-panel')).to_have_attribute('open', '')
            for width in (390, 1365):
                page.set_viewport_size({'width': width, 'height': 844})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            screenshot = Path('artifacts/completion/implementation.png')
            screenshot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshot))
            page.goto((Path(__file__).resolve().parents[1] / 'docs/features/prototypes/completion/index.html').as_uri())
            expect(page.locator('body')).not_to_contain_text('体检')
            expect(page.locator('body')).not_to_contain_text('可补全')
            expect(page.locator('body')).not_to_contain_text('件可补')
            page.locator('[data-open-item]').first.click()
            expect(page.locator('[data-advice]')).not_to_have_attribute('open', '')
            page.locator('[data-advice] summary').click()
            expect(page.locator('[data-sugg]').first).to_be_visible()
            assert not errors, errors
            browser.close()
            print('PASS: folded entry, attribute removal, capture/save/automatic reevaluation, prototype, mobile/desktop layout')
    finally:
        server.shutdown()
