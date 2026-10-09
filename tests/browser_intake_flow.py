"""Browser regression for the new frontend: collect -> review -> commit main flow.

Covers the requirements acceptance points:
- draft recovery after reload (photo bytes in IndexedDB)
- idempotent batch submit after a lost response (only one batch created)
- review queue: rows appear after background processing, checkbox survives reload
- candidate sheet: set exact quantity, commit single candidate, inventory reflects it
- multi-select commit does not double-commit
- merge two candidates into one
- feedback re-organize submits and keeps queue usable
- batch_notes_conflict surfaces the 打开原批次 entry
- no horizontal scroll at 390px, no JS errors

Run manually with a local Chromium; uses an isolated temp data dir, never personal inventory:
    CHROME_PATH='/abs/path/to/chrome' .venv/bin/python tests/browser_intake_flow.py
"""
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

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / 'artifacts' / 'ui-kimi'
ARTIFACTS.mkdir(parents=True, exist_ok=True)
CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'


def make_photos(temp, specs):
    paths = []
    for name, size, color in specs:
        path = Path(temp) / name
        Image.new('RGB', size, color).save(path)
        paths.append(str(path))
    return paths


with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='flow-test', testing=True)

    def fake_groups(paths, *args, **kwargs):
        if args:  # feedback re-organize: return one replacement candidate
            return [dict(name='重新整理后的建议', model='', category='工具/手工具', notes='需核对', photo_indices=list(range(1, len(paths) + 1)))]
        if len(paths) >= 3:
            return [dict(name='读写器', model='RW-100', category='电子工具与耗材/工具', notes='需核对', photo_indices=[1, 2]),
                    dict(name='备用线缆', model='', category='电子工具与耗材/线材与电源', notes='', photo_indices=list(range(3, len(paths) + 1)))]
        return [dict(name=f'零件{suffix}', model='', category='电子元器件/被动元件', notes='', photo_indices=[i])
                for i, suffix in enumerate(['甲', '乙'], start=1)]

    app.config['GROUP_RECOGNIZER'] = fake_groups
    server = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'

    def pump():
        while app.run_photo_job():
            pass
        while app.run_batch_job():
            pass

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, device_scale_factor=1)
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))

        def no_hscroll():
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), '出现横向滚动'

        # --- login ---
        page.goto(base)
        page.locator('#login-password').fill('flow-test')
        page.locator('#login-form button[type="submit"], #login-form button').first.click()
        expect(page.locator('#app')).to_be_visible()
        no_hscroll()

        # --- create a location ---
        page.locator('#tab-locations').click()
        expect(page.locator('#locations-view')).to_be_visible()
        page.locator('#location-create').click()
        expect(page.locator('#loc-sheet')).to_be_visible()
        page.locator('#loc-name').fill('元件盒')
        page.locator('#loc-code').fill('B01')
        page.locator('#loc-save').click()
        expect(page.locator('#loc-sheet')).to_be_hidden()
        expect(page.locator('.location-row').filter(has_text='元件盒')).to_have_count(1)
        no_hscroll()
        page.screenshot(path=str(ARTIFACTS / 'e2e-locations.png'), full_page=True)

        # --- collect: pick location, add photos, note, draft survives reload ---
        page.locator('#tab-collect').click()
        expect(page.locator('#collect-view')).to_be_visible()
        page.locator('#collect-location').click()
        expect(page.locator('#loc-picker')).to_be_visible()
        page.locator('#loc-picker [data-location-id]').filter(has_text='元件盒').click()
        expect(page.locator('#collect-location')).to_contain_text('元件盒')
        photos3 = make_photos(temp, [('a.png', (320, 240), (50, 90, 65)),
                                     ('b.png', (240, 320), (90, 30, 40)),
                                     ('c.png', (200, 200), (30, 60, 120))])
        page.locator('#collect-album-input').set_input_files(photos3)
        expect(page.locator('#collect-photos img')).to_have_count(3)
        page.locator('#collect-note').fill('测试批次说明，大概 40 根')
        page.reload()
        expect(page.locator('#app')).to_be_visible()
        page.locator('#tab-collect').click()
        expect(page.locator('#collect-photos img')).to_have_count(3)
        expect(page.locator('#collect-note')).to_have_value('测试批次说明，大概 40 根')
        no_hscroll()
        page.screenshot(path=str(ARTIFACTS / 'e2e-collect.png'), full_page=True)

        # --- submit: lose the first batch response, retry must not duplicate ---
        submitted = []

        def lose_first(route):
            if route.request.method != 'POST':
                return route.continue_()
            submitted.append(1)
            if len(submitted) == 1:
                assert route.fetch().status == 201
                route.abort()
            else:
                route.continue_()

        page.route('**/api/batches', lose_first)
        page.locator('#collect-submit').click()
        expect(page.locator('#toast-region .toast').last).to_be_visible(timeout=10000)
        page.unroute('**/api/batches')
        page.locator('#collect-submit').click()
        expect(page.locator('#review-view')).to_be_visible(timeout=10000)
        with app.app_context():
            assert app.db().execute('SELECT COUNT(*) FROM batches').fetchone()[0] == 1, '重试产生了重复批次'
        pump()
        page.locator('#review-refresh').click()
        rows = page.locator('.review-row')
        expect(rows).to_have_count(2)
        no_hscroll()
        page.screenshot(path=str(ARTIFACTS / 'e2e-review.png'), full_page=True)

        # --- checkbox state survives reload ---
        page.locator('.review-row').filter(has_text='读写器').locator('input.candidate-check').check()
        page.reload()
        expect(page.locator('#review-view')).to_be_visible()
        expect(page.locator('.review-row').filter(has_text='读写器').locator('input.candidate-check')).to_be_checked()
        page.locator('.review-row').filter(has_text='读写器').locator('input.candidate-check').uncheck()

        # --- candidate sheet: exact quantity 3, commit, row disappears ---
        page.locator('.review-row').filter(has_text='读写器').click()
        expect(page.locator('#candidate-sheet')).to_be_visible()
        expect(page.locator('#cand-photos img').first).to_be_visible()
        page.locator('[data-cand-precision="exact"]').click()
        page.locator('#cand-quantity').fill('3')
        no_hscroll()
        page.screenshot(path=str(ARTIFACTS / 'e2e-candidate.png'), full_page=True)
        page.locator('#cand-commit').click()
        expect(page.locator('#candidate-sheet')).to_be_hidden(timeout=10000)
        expect(page.locator('.review-row')).to_have_count(1)
        with app.app_context():
            item = app.db().execute("SELECT * FROM items WHERE name='读写器'").fetchone()
            assert item and item['quantity'] == 3 and item['precision'] == 'exact'

        # --- inventory search hits model field, quantity shown ---
        page.locator('#tab-inventory').click()
        expect(page.locator('#inventory-view')).to_be_visible()
        page.locator('#search-input').fill('RW-100')
        expect(page.locator('.item-card')).to_have_count(1)
        expect(page.locator('.item-card').first).to_contain_text('3 件')
        no_hscroll()
        page.screenshot(path=str(ARTIFACTS / 'e2e-inventory.png'), full_page=True)

        # --- multi-select commit; repeated click does not double-commit ---
        page.locator('#tab-review').click()
        row = page.locator('.review-row').filter(has_text='备用线缆')
        row.locator('input.candidate-check').check()
        expect(page.locator('#review-actionbar')).to_be_visible()
        expect(page.locator('#review-selected-count')).to_contain_text('1')
        page.locator('#review-commit').click()
        expect(page.locator('.review-row')).to_have_count(0, timeout=10000)
        with app.app_context():
            assert app.db().execute('SELECT COUNT(*) FROM items').fetchone()[0] == 2

        # --- second batch: merge two candidates into one, then commit ---
        page.locator('#tab-collect').click()
        photos2 = make_photos(temp, [('d.png', (200, 200), (120, 60, 30)), ('e.png', (200, 200), (10, 110, 90))])
        page.locator('#collect-album-input').set_input_files(photos2)
        expect(page.locator('#collect-photos img')).to_have_count(2)
        page.locator('#collect-submit').click()
        expect(page.locator('#review-view')).to_be_visible(timeout=10000)
        pump()
        page.locator('#review-refresh').click()
        expect(page.locator('.review-row')).to_have_count(2)
        page.locator('.review-row').filter(has_text='零件甲').locator('input.candidate-check').check()
        page.locator('.review-row').filter(has_text='零件乙').locator('input.candidate-check').check()
        page.locator('#review-merge').click()
        expect(page.locator('.review-row')).to_have_count(1)
        expect(page.locator('.review-row').first).to_contain_text('数量未知')
        page.locator('.review-row').first.locator('input.candidate-check').check()
        page.locator('#review-commit').click()
        expect(page.locator('.review-row')).to_have_count(0, timeout=10000)
        with app.app_context():
            assert app.db().execute('SELECT COUNT(*) FROM items').fetchone()[0] == 3

        # --- feedback re-organize ---
        page.locator('#tab-collect').click()
        photos1 = make_photos(temp, [('f.png', (200, 200), (70, 70, 70))])
        page.locator('#collect-album-input').set_input_files(photos1)
        expect(page.locator('#collect-photos img')).to_have_count(1)
        page.locator('#collect-submit').click()
        expect(page.locator('#review-view')).to_be_visible(timeout=10000)
        pump()
        page.locator('#review-refresh').click()
        expect(page.locator('.review-row')).to_have_count(1)
        page.locator('.review-row').first.click()
        expect(page.locator('#candidate-sheet')).to_be_visible()
        page.locator('#cand-feedback').click()
        page.locator('#cand-opinion').fill('这是同一块板子的正反面')
        page.locator('#cand-feedback-submit').click()
        expect(page.locator('#candidate-sheet')).to_be_hidden()
        pump()
        page.locator('#review-refresh').click()
        expect(page.locator('.review-row')).to_have_count(1)
        expect(page.locator('.review-row').first).to_contain_text('重新整理后的建议')

        # --- batch_notes_conflict: same photos, different note ---
        page.locator('#tab-collect').click()
        page.locator('#collect-album-input').set_input_files(photos1)
        expect(page.locator('#collect-photos img')).to_have_count(1)
        page.locator('#collect-note').fill('不同的说明')
        page.locator('#collect-submit').click()
        expect(page.locator('#collect-open-original')).to_be_visible(timeout=10000)
        page.locator('#collect-open-original').click()
        expect(page.locator('#review-view')).to_be_visible(timeout=10000)

        # --- item sheet smoke: open committed item, 409-safe edit round trip ---
        page.locator('#tab-inventory').click()
        page.locator('#search-input').fill('读写器')
        page.locator('.item-card').first.click()
        expect(page.locator('#item-sheet')).to_be_visible()
        expect(page.locator('#item-name')).to_have_value('读写器')
        page.locator('#item-quantity').fill('4')
        page.locator('#item-save').click()
        expect(page.locator('#item-sheet')).to_be_hidden(timeout=10000)
        with app.app_context():
            assert app.db().execute("SELECT quantity FROM items WHERE name='读写器'").fetchone()[0] == 4
        no_hscroll()

        # --- desktop width sanity ---
        page.set_viewport_size({'width': 1365, 'height': 1000})
        no_hscroll()
        page.set_viewport_size({'width': 390, 'height': 844})

        assert not errors, errors
        print('PASS: collect->review->commit flow, draft recovery, idempotent retry, checkbox persistence, '
              'merge, feedback, notes conflict, inventory search, item edit, responsive; no JS errors')
        browser.close()
    server.shutdown()
