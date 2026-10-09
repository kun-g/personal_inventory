"""Browser end-to-end: collect photos -> background grouping -> review -> commit -> find in inventory.

Runs against a temporary data directory with a fake recognizer; never touches data/ or port 8765.
Skips when Playwright or a Chromium build is unavailable.
"""
import glob
import os
import threading
from pathlib import Path

import pytest
from PIL import Image

playwright = pytest.importorskip('playwright.sync_api')
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def chrome_path():
    if os.environ.get('CHROME_PATH'):
        return os.environ['CHROME_PATH']
    found = sorted(glob.glob(os.path.expanduser('~/Library/Caches/ms-playwright/chromium-*/chrome-mac*/*.app/Contents/MacOS/*')))
    return found[-1] if found else None


@pytest.fixture
def server(tmp_path):
    app = create_app(tmp_path / 'data', password='flow-test', testing=True)
    names = iter(['ESP32 开发板', 'USB 数据线', '杜邦线', '电阻包', '面包板'])
    app.config['GROUP_RECOGNIZER'] = lambda paths, *a, **k: [
        dict(name=next(names, '物品'), model='ESP32-WROOM-32' if i == 1 else '', category='开发板与模块/开发板' if i == 1 else '电子工具与耗材/线材与电源',
             notes='', photo_indices=[i]) for i in range(1, len(paths) + 1)]
    srv = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app, f'http://127.0.0.1:{srv.server_port}'
    srv.shutdown()


def photos(tmp_path, n):
    out = []
    for i in range(n):
        p = tmp_path / f'p{i}.jpg'
        Image.new('RGB', (240, 180), (40 * i % 255, 120, 200 - 30 * i)).save(p)
        out.append(str(p))
    return out


def count(app, sql):
    with app.app_context():
        return app.db().execute(sql).fetchone()[0]


def no_hscroll(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_collect_to_inventory(server, tmp_path):
    exe = chrome_path()
    if not exe:
        pytest.skip('Chromium not installed')
    app, url = server
    shots = os.environ.get('UI_SCREENSHOTS')
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=exe, headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        expect = playwright.expect

        # Login
        page.goto(url)
        page.locator('#password').fill('wrong')
        page.locator('#login-form button[type=submit]').click()
        expect(page.locator('#login-error')).to_have_text('访问口令不正确')
        page.locator('#password').fill('flow-test')
        page.locator('#login-form button[type=submit]').click()
        expect(page.locator('#title')).to_have_text('收集')

        # Location: create in place from the picker
        page.locator('#collect-location').click()
        page.get_by_role('button', name='新建位置').click()
        page.locator('input[name=location-name]').fill('元件盒')
        page.locator('input[name=location-code]').fill('A03')
        page.get_by_role('button', name='创建').click()
        expect(page.locator('#collect-location')).to_contain_text('元件盒')

        # Pick 3 photos; bytes go to IndexedDB, then survive a reload
        page.locator('input[aria-label=从相册选择]').set_input_files(photos(tmp_path, 3))
        expect(page.locator('#collect-photos .thumb img')).to_have_count(3)
        page.locator('#collect-note').fill('买 ESP32 时送的线')
        page.wait_for_timeout(300)
        page.reload()
        expect(page.locator('#collect-photos .thumb img')).to_have_count(3)
        expect(page.locator('#collect-note')).to_have_value('买 ESP32 时送的线')
        assert page.evaluate("[...document.querySelectorAll('#collect-photos .thumb img')].every(i => i.naturalWidth > 0)")
        no_hscroll(page)
        if shots:
            page.screenshot(path=f'{shots}/1-collect.png')

        # Network drops on the second upload: draft is kept, retry finishes, one batch only
        hits = []

        def flaky(route):
            hits.append(1)
            if len(hits) == 2:
                route.abort()
            else:
                route.continue_()
        page.route('**/api/photos', flaky)
        page.locator('#collect-submit').click()
        expect(page.locator('#collect-error')).to_be_visible()
        expect(page.locator('#collect-submit')).to_contain_text('已传 1/3')
        page.unroute('**/api/photos')
        page.locator('#collect-submit').click()
        expect(page.locator('#title')).to_have_text('待整理')
        assert count(app, 'SELECT COUNT(*) FROM batches') == 1
        expect(page.locator('.proc-card')).to_have_count(1)

        # Background work finishes; polling shows the candidates
        while app.run_photo_job():
            pass
        while app.run_batch_job():
            pass
        expect(page.locator('li.cand')).to_have_count(3, timeout=10000)
        expect(page.locator('.proc-card')).to_have_count(0)

        # Review the first candidate: exact quantity 3, confirm; the next one opens automatically
        first = page.locator('li.cand').first
        expect(first).to_contain_text('ESP32 开发板')
        first.locator('.row-main').click()
        editor = page.locator('li.cand.open .editor')
        expect(editor.locator('.name-input')).to_have_value('ESP32 开发板')
        editor.locator('.qty .seg button[data-value=exact]').click()
        editor.locator('.qty-n').fill('3')
        no_hscroll(page)
        if shots:
            page.screenshot(path=f'{shots}/2-review.png')
        editor.locator('#review-confirm').click()
        expect(page.locator('li.cand')).to_have_count(2)
        expect(page.locator('li.cand.open')).to_have_count(1)
        assert count(app, 'SELECT COUNT(*) FROM items') == 1

        # Close the auto-opened row with the back gesture, then bulk-commit the remaining two
        page.go_back()
        expect(page.locator('li.cand.open')).to_have_count(0)
        page.get_by_role('button', name='全选').click()
        expect(page.locator('#bulk-commit')).to_have_text('入库 2 件')
        page.locator('#bulk-commit').dblclick()
        expect(page.locator('li.cand')).to_have_count(0)
        page.wait_for_timeout(500)
        assert count(app, 'SELECT COUNT(*) FROM items') == 3
        assert count(app, "SELECT COUNT(*) FROM items WHERE quantity=3 AND precision='exact'") == 1

        # Inventory: model search hits, quantity shows 3
        page.locator('.tabbar [data-view=inventory]').click()
        page.locator('#inventory-search').fill('wroom')
        expect(page.locator('.card')).to_have_count(1)
        expect(page.locator('.card')).to_contain_text('3 件')
        no_hscroll(page)

        # Item detail: edit, conflicting save keeps the form, rebase then save works
        page.locator('.card').click()
        page.locator('#item-name').fill('ESP32 DevKitC')
        item_id = page.locator('.card').get_attribute('data-id')
        with app.test_client() as client:
            client.post('/api/login', json={'password': 'flow-test'}, headers={'X-Inventory-Client': 'web'})
            item = next(i for i in client.get('/api/items').get_json() if i['id'] == item_id)
            r = client.put(f'/api/items/{item_id}', json={**item, 'notes': '另一端修改', 'operation_id': '7d0f4b8e-3f55-4d0c-9a59-0d7f0d4c1a11', 'reason': 'test'},
                           headers={'X-Inventory-Client': 'web'})
            assert r.status_code == 200
        page.locator('#item-save').click()
        expect(page.locator('#item-conflict')).to_be_visible()
        expect(page.locator('#item-name')).to_have_value('ESP32 DevKitC')
        page.locator('#item-rebase').click()
        expect(page.locator('#item-name')).to_have_value('ESP32 DevKitC')
        page.locator('#item-save').click()
        expect(page.locator('#item-save')).to_be_disabled()
        with app.app_context():
            row = app.db().execute('SELECT name, notes, version FROM items WHERE id=?', (item_id,)).fetchone()
        assert (row['name'], row['notes'], row['version']) == ('ESP32 DevKitC', '另一端修改', 3)

        # QR entry: /?location=<id> lands on that location's items
        with app.app_context():
            loc_id = app.db().execute("SELECT id FROM locations WHERE code='A03'").fetchone()[0]
        page.goto(f'{url}/?location={loc_id}')
        expect(page.locator('.scope')).to_contain_text('元件盒')
        expect(page.locator('.card')).to_have_count(3)
        no_hscroll(page)
        page.set_viewport_size({'width': 1365, 'height': 900})
        no_hscroll(page)
        assert not errors, errors
        browser.close()


def test_conflict_merge_and_feedback(server, tmp_path):
    exe = chrome_path()
    if not exe:
        pytest.skip('Chromium not installed')
    app, url = server
    app.config['GROUP_RECOGNIZER'] = lambda paths, *a, **k: (
        [dict(name='合并后的板子', model='', category='开发板与模块/开发板', notes='', photo_indices=list(range(1, len(paths) + 1)))] if a else
        [dict(name=f'候选{i}', model='', category='', notes='', photo_indices=[i]) for i in range(1, len(paths) + 1)])
    expect = playwright.expect
    files = photos(tmp_path, 3)
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=exe, headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(url)
        page.locator('#password').fill('flow-test')
        page.locator('#login-form button[type=submit]').click()
        page.locator('#collect-location').click()
        page.get_by_role('option', name='未定位').click()

        # First submission, then the same photos with a different note -> conflict -> open original
        page.locator('input[aria-label=从相册选择]').set_input_files(files[:2])
        expect(page.locator('#collect-photos .thumb img')).to_have_count(2)
        page.locator('#collect-submit').click()
        expect(page.locator('#title')).to_have_text('待整理')
        page.locator('.tabbar [data-view=collect]').click()
        page.locator('input[aria-label=从相册选择]').set_input_files(files[:2])
        expect(page.locator('#collect-photos .thumb img')).to_have_count(2)
        page.locator('#collect-note').fill('其实是同一块板子')
        page.locator('#collect-submit').click()
        expect(page.locator('#collect-conflict')).to_be_visible()
        page.locator('#collect-open-original').click()
        expect(page.locator('#title')).to_have_text('待整理')
        assert count(app, 'SELECT COUNT(*) FROM batches') == 1
        page.locator('.tabbar [data-view=collect]').click()
        expect(page.locator('#collect-photos .thumb img')).to_have_count(0)
        expect(page.locator('#collect-orphan textarea')).to_have_value('其实是同一块板子')
        expect(page.locator('#collect-note')).to_have_value('')
        page.locator('#collect-orphan .link').click()
        expect(page.locator('#collect-orphan')).to_have_count(0)

        while app.run_photo_job():
            pass
        while app.run_batch_job():
            pass
        page.locator('.tabbar [data-view=review]').click()
        expect(page.locator('li.cand')).to_have_count(2, timeout=10000)

        # Merge two candidates into one: quantity becomes unknown
        page.locator('li.cand .check').nth(0).click()
        page.locator('li.cand .check').nth(1).click()
        page.locator('#bulk-merge').click()
        expect(page.locator('li.cand')).to_have_count(1)
        expect(page.locator('li.cand')).to_contain_text('数量未知')

        # "识别有误" -> feedback; row shows reorganizing, then the new suggestion
        page.locator('li.cand .row-main').click()
        page.get_by_role('button', name='识别有误').click()
        page.locator('textarea.opinion').fill('这是一块 ESP32 板子的正反面')
        page.get_by_role('button', name='重新整理').click()
        expect(page.locator('li.cand .badge.busy')).to_be_visible()
        while app.run_batch_job():
            pass
        expect(page.locator('li.cand')).to_contain_text('合并后的板子', timeout=10000)
        page.wait_for_timeout(2000)
        page.reload()
        expect(page.locator('li.cand')).to_contain_text('合并后的板子')
        assert not errors, errors
        browser.close()
