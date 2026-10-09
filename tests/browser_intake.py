"""Collect-to-commit flow on a temporary server. Never touches real inventory."""
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from app import create_app

ROOT = Path(__file__).resolve().parents[1]
CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'


def main():
    with tempfile.TemporaryDirectory() as temp:
        app = create_app(Path(temp) / 'data', password='intake-test', testing=True)
        app.config['GROUP_RECOGNIZER'] = lambda paths, *args, **kwargs: [dict(
            name='待确认物品', model='ESP32-S3', category='开发板与模块/开发板', notes='需核对',
            photo_indices=list(range(1, len(paths) + 1)))]
        server = make_server('127.0.0.1', 0, app, threaded=True)
        assert server.server_port != 8765
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}/')
            page.locator('#password').fill('intake-test')
            page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()
            page.locator('nav [data-view=collect]').click()
            page.locator('#collect-location').click()
            page.locator('#location-name').fill('电阻盒')
            page.locator('#location-code').fill('R01')
            page.locator('#location-form button').click()
            expect(page.locator('#view-collect')).to_be_visible()
            expect(page.locator('#batch-location')).not_to_have_value('')
            paths = []
            for index, color in enumerate(((40, 90, 70), (180, 90, 40))):
                path = Path(temp) / f'{index}.png'
                Image.new('RGB', (240, 180), color).save(path)
                paths.append(str(path))
            page.locator('#batch-files').set_input_files(paths)
            expect(page.locator('#batch-photo-draft img')).to_have_count(2)
            note = '这袋电阻大概 40 个'
            page.locator('#batch-note').fill(note)
            page.evaluate('batchLocalChain')
            page.reload()
            expect(page.locator('#view-batch')).to_be_visible()
            page.locator('nav [data-view=collect]').click()
            expect(page.locator('#batch-photo-draft img')).to_have_count(2)
            expect(page.locator('#batch-note')).to_have_value(note)
            page.locator('#batch-start').click()
            expect(page.locator('#view-batch')).to_be_visible()
            expect(page.locator('#batch-list')).to_contain_text('后台整理中')
            while app.run_photo_job():
                pass
            while app.run_batch_job():
                pass
            page.locator('#review-refresh').click()
            expect(page.locator('.review-row')).to_have_count(1)
            page.locator('[data-review-open]').click()
            expect(page.locator('#review-quantity')).to_be_visible()
            page.locator('#review-name').fill('测试电阻袋')
            page.locator('#review-precision').select_option('exact')
            page.locator('#review-quantity').fill('3')
            page.locator('#review-unit').fill('个')
            page.locator('#review-form button[type=submit]').click()
            expect(page.locator('#batch-feedback')).to_contain_text('1 件已入库')
            expect(page.locator('[data-review-open]')).to_have_count(0)
            page.locator('nav [data-view=find]').click()
            page.locator('#search').fill('ESP32-S3')
            expect(page.locator('.item-card')).to_have_count(1)
            expect(page.locator('.item-card')).to_contain_text('测试电阻袋')
            expect(page.locator('.item-card')).to_contain_text('3 个')
            page.locator('.item-card').click()
            expect(page.locator('#detail-dialog')).to_be_visible()
            expect(page.locator('#edit-quantity')).to_have_value('3')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            height = page.locator('nav button').first.bounding_box()['height']
            assert height >= 44, height
            assert not errors, errors
            browser.close()
        server.shutdown()
    print('browser_intake ok')


if __name__ == '__main__':
    main()
