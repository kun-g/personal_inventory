"""Synthetic end-to-end standalone bulk review, at 390px and desktop widths."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from scripts.inventory_review.server import ReviewStore, make_server
from test_inventory_review import make_review, payload, round_for

ARTIFACTS = Path(__file__).resolve().parents[1] / 'artifacts/issue-89'


def run():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='bulk-review-') as directory:
        path = Path(directory)
        seed = make_review(path)
        # Enough rows to assess a continuous batch, without private photos.
        for i in range(5, 25):
            seed['candidates'].append({'review_id': f'A{i:02}', 'name': f'待核对物品 {i}', 'region': '收纳区',
                                       'images': [{'photo_id': 'other'}]})
        seed['candidates'].append({
            'review_id': 'A99', 'name': '部分失效', 'region': '收纳区', 'parent_review_id': 'A02',
            'images': [{'photo_id': 'other', 'boxes': [[.1, .2, .2, .2]]}, {'path': 'missing-photo.png'}],
        })
        (path / 'seed.json').write_text(json.dumps(seed, ensure_ascii=False))
        store = ReviewStore(path)
        server = make_server(store)
        assert server.server_port not in (8765, 8791)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get('CHROME_PATH', pw.chromium.executable_path), headless=True)
                page = browser.new_page(viewport={'width': 390, 'height': 844})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(base)
                expect(page.locator('.card')).to_have_count(25)
                assert not path.joinpath('answers.json').exists()
                page.locator('[data-id="A01"] [data-act="confirm"]').click()
                expect(page.locator('.card[data-id="A01"]')).to_have_attribute('data-choice', 'existing')
                page.locator('[data-id="A02"] [data-act="new"]').click()
                page.locator('[data-toggle="A02"]').click()
                page.locator('[data-field="notes"]').fill('保存之前写的备注')
                page.locator('#undo').click()
                expect(page.locator('[data-field="notes"]')).to_have_value('保存之前写的备注')
                expect(page.locator('.card[data-id="A02"]')).to_have_attribute('data-choice', '')
                page.locator('[data-id="A02"] [data-act="new"]').click()
                page.locator('[data-field="precision"]').select_option('exact')
                expect(page.locator('[data-field="quantity"]')).to_have_value('')
                expect(page.locator('[data-field="unit"]')).to_have_value('')
                # The current cup has two boxes; another same-photo object has one.
                expect(page.locator('.body .bbox.active')).to_have_count(2)
                expect(page.locator('.body .bbox.other')).to_have_count(1)
                page.locator('.body img').first.wait_for(state='visible')
                page.wait_for_function('Array.from(document.images).every(i => i.complete)')
                for node in page.locator('.thumb .image-stage').all():
                    sizes = node.evaluate('el => [el.getBoundingClientRect().width, el.querySelector("img").getBoundingClientRect().width, el.getBoundingClientRect().height, el.querySelector("img").getBoundingClientRect().height]')
                    assert abs(sizes[0]-sizes[1]) < 1 and abs(sizes[2]-sizes[3]) < 1, sizes
                    assert sizes[2] <= 61
                ratios = page.locator('.body .image-stage').evaluate('''node => {
                  const i=node.querySelector('img').getBoundingClientRect(); const b=node.querySelector('.bbox.active').getBoundingClientRect();
                  return [(b.left-i.left)/i.width,(b.top-i.top)/i.height,b.width/i.width,b.height/i.height]
                }''')
                assert all(abs(a-b) < .003 for a,b in zip(ratios, [.6,.3,.3,.5])), ratios
                page.locator('.body [data-zoom]').click()
                expect(page.locator('#lightbox .bbox.active')).to_have_count(2)
                page.screenshot(path=str(ARTIFACTS / 'mobile-lightbox.png'), full_page=False)
                page.locator('#lightbox-legend [data-target-candidate="A01"]').click()
                expect(page.locator('.card[data-id="A01"] .body')).to_be_visible()
                # Quantity validation identifies the row and preserves the local draft.
                page.locator('[data-toggle="A02"]').click()
                page.locator('[data-field="quantity"]').fill('abc')
                page.locator('#save').click()
                expect(page.locator('#banner')).to_contain_text('A02')
                expect(page.locator('[data-field="quantity"]')).to_have_value('abc')
                page.locator('[data-field="quantity"]').fill('')
                page.locator('#save').click()
                expect(page.locator('#banner')).to_contain_text('核对已保存')
                assert store.read_answers()['revision'] == 1
                # Local draft survives a reload.
                page.locator('[data-field="notes"]').fill('刷新后应该还在')
                page.reload()
                expect(page.locator('#banner')).to_contain_text('草稿已恢复')
                page.locator('[data-toggle="A02"]').click()
                expect(page.locator('[data-field="notes"]')).to_have_value('刷新后应该还在')
                # Send a save, then continue editing while the response is held.
                held = []
                def hold(route):
                    if route.request.method == 'POST':
                        held.append((route, route.fetch()))
                    else:
                        route.continue_()
                page.route('**/api/answers', hold)
                page.locator('#save').click()
                page.wait_for_function('saving === true')
                assert held
                page.locator('[data-field="notes"]').fill('保存过程中继续编辑')
                route, response = held.pop(); route.fulfill(response=response)
                expect(page.locator('#banner')).to_contain_text('新修改仍待保存')
                expect(page.locator('[data-field="notes"]')).to_have_value('保存过程中继续编辑')
                page.unroute('**/api/answers', hold)
                page.locator('#save').click()
                expect(page.locator('#banner')).to_contain_text('核对已保存')
                # Concurrent server edit and local edit require an explicit field choice.
                page.locator('[data-field="name"]').fill('本机杯名')
                remote = store.read_answers()
                remote['answers']['A02']['name'] = '服务器杯名'
                remote['answers']['A03'] = {'choice':'reshoot','name':'无定位候选','notes':'请补拍铭牌'}
                store.save(payload(store, remote['answers'], remote['revision']))
                page.locator('#save').click()
                expect(page.locator('#banner')).to_contain_text('本机输入已保留')
                expect(page.locator('[data-field="name"]')).to_have_value('本机杯名')
                page.reload()
                expect(page.locator('#conflict-bar')).to_be_visible()
                page.locator('#restore-conflict').click()
                expect(page.locator('.merge-conflict')).to_have_count(1)
                expect(page.locator('.merge-conflict')).to_contain_text('本机杯名')
                expect(page.locator('.merge-conflict')).to_contain_text('服务器杯名')
                page.locator('[data-resolve][data-side="local"]').click()
                page.locator('#save').click()
                expect(page.locator('#banner')).to_contain_text('核对已保存')
                assert store.read_answers()['answers']['A03']['choice'] == 'reshoot'
                # Invalid box editor text remains recoverable across row switches/reloads.
                page.locator('[data-toggle="A02"]').click()
                page.locator('.shot details summary').click()
                page.locator('[data-boxes]').fill('[[0.8,0,0.4,1]]')
                page.reload()
                page.locator('[data-toggle="A02"]').click()
                page.locator('.shot details summary').click()
                expect(page.locator('[data-boxes]')).to_have_value('[[0.8,0,0.4,1]]')
                page.locator('[data-boxes]').fill('[[0.6,0.3,0.3,0.5]]')
                page.locator('#save').click()
                expect(page.locator('#banner')).to_contain_text('核对已保存')
                page.locator('.shot details summary').click()
                page.locator('[data-clear-boxes]').click()
                expect(page.locator('.body .bbox.active')).to_have_count(0)
                page.locator('#undo').click()
                expect(page.locator('.body .bbox.active')).to_have_count(1)
                page.locator('#save').click()
                expect(page.locator('#banner')).to_contain_text('核对已保存')
                # Actual receipt changes no answers; changing processed annotations never proposes another creation.
                saved = store.read_answers()
                receipt = round_for(saved)
                receipt['reshoot'] = [{'review_id':'A03','name':'无定位候选'}]
                before = store.answers_path.read_bytes()
                store.append_round(receipt); store.append_round(receipt)
                assert store.answers_path.read_bytes() == before
                page.locator('#refresh-receipt').click()
                expect(page.locator('#processing-summary')).to_contain_text('实际库存回执 1 项')
                expect(page.locator('.card[data-id="A02"] .body')).to_contain_text('库存现状：已入库')
                page.locator('#open-only').check()
                expect(page.locator('.card[data-id="A02"]')).to_have_count(0)
                expect(page.locator('.card[data-id="A03"]')).to_have_count(1)
                page.locator('#open-only').uncheck()
                page.locator('[data-toggle="A02"]').click() if page.locator('.card[data-id="A02"] .body').count() == 0 else None
                page.locator('[data-field="notes"]').fill('已处理后修改')
                page.locator('#save').click()
                expect(page.locator('.card[data-id="A02"] .processing-note')).to_contain_text('待同步')
                assert next(r for r in store.pending()['pending'] if r['review_id']=='A02')['action'] == 'update'
                page.locator('#query').fill('请补拍铭牌')
                expect(page.locator('.card')).to_have_count(1)
                page.locator('#query').fill('')
                page.locator('#region').select_option('桌面')
                expect(page.locator('.card')).to_have_count(2)
                page.locator('#region').select_option('')
                page.locator('[data-toggle="A99"]').click()
                page.locator('.card[data-id="A99"]').scroll_into_view_if_needed()
                expect(page.locator('.card[data-id="A99"]')).to_contain_text('从 A02 拆出')
                expect(page.locator('.card[data-id="A99"] .shot-missing')).to_contain_text('照片文件不存在')
                expect(page.locator('.card[data-id="A99"] .shot-missing')).to_contain_text('其余照片仍可核对')
                expect(page.locator('.card[data-id="A99"] .shot img')).to_be_visible()
                legend = page.locator('.card[data-id="A99"] .legend button').first.bounding_box()
                assert legend['height'] >= 44 and legend['width'] >= 44, legend
                issue_shots = ARTIFACTS.parent / 'issue-95'
                issue_shots.mkdir(parents=True, exist_ok=True)
                page.locator('.card[data-id="A99"] .shot-missing').screenshot(path=str(issue_shots / 'missing-placeholder.png'))
                page.screenshot(path=str(issue_shots / 'mobile-missing-and-legend.png'), full_page=False)
                page.locator('[data-toggle="A02"]').click() if page.locator('.card[data-id="A02"] .body').count() else None
                page.screenshot(path=str(ARTIFACTS / 'mobile-list.png'), full_page=False)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.set_viewport_size({'width':1365,'height':900})
                if page.locator('.card[data-id="A99"] .shot-missing').count() == 0:
                    page.locator('[data-toggle="A99"]').click()
                page.locator('.card[data-id="A99"]').scroll_into_view_if_needed()
                page.screenshot(path=str(issue_shots / 'desktop-missing-and-legend.png'), full_page=False)
                legend = page.locator('.card[data-id="A99"] .legend button').first.bounding_box()
                assert legend['height'] >= 44 and legend['width'] >= 44, legend
                page.screenshot(path=str(ARTIFACTS / 'desktop-list.png'), full_page=False)
                page.locator('[data-toggle="A02"]').click()
                page.screenshot(path=str(ARTIFACTS / 'desktop-expanded.png'), full_page=False)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                # Broken local JSON is exported intact, never overwritten on load.
                page.evaluate("localStorage.setItem(LOCAL_KEY, '{broken-local-draft')")
                page.reload()
                expect(page.locator('#banner')).to_contain_text('原内容未覆盖')
                assert page.evaluate('localStorage.getItem(LOCAL_KEY)') == '{broken-local-draft'
                page.locator('.more summary').click()
                with page.expect_download() as download_info:
                    page.locator('#download').click()
                downloaded = json.loads(Path(download_info.value.path()).read_text())
                assert '{broken-local-draft' in downloaded['unreadableStores'].values()
                assert not errors, errors
                browser.close()
            print('bulk review browser: mobile + desktop passed; synthetic screenshots in artifacts/issue-89')
        finally:
            server.shutdown(); server.server_close(); thread.join()


if __name__ == '__main__':
    run()
