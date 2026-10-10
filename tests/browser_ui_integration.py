"""Issue #52: selected screens and critical interactions on synthetic, isolated inventory."""
import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H, uid

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / os.environ.get('INVENTORY_BROWSER_ARTIFACTS', 'artifacts/issue-52')
CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
logging.getLogger('werkzeug').setLevel(logging.ERROR)


def picture(seed):
    image = Image.new('RGB', (640, 480), ['#e8eadf', '#e8e1d6', '#dce4e5'][seed % 3])
    draw = ImageDraw.Draw(image)
    x = 180 + seed * 3
    draw.rounded_rectangle((x, 115, x + 220, 355), radius=18, fill=['#325746', '#9c7258', '#405568'][seed % 3])
    draw.rounded_rectangle((x + 18, 138, x + 202, 265), radius=8, fill='#ecefe5')
    draw.text((x + 65, 185), f'YOUWU {seed}', fill='#325746', font_size=22)
    draw.ellipse((x + 88, 295, x + 126, 333), fill='#c4cfb0')
    out = io.BytesIO(); image.save(out, 'JPEG'); return out.getvalue()


with tempfile.TemporaryDirectory(prefix='issue52-') as temp:
    app = create_app(Path(temp) / 'data', password='ui-test', testing=True)
    if os.environ.get('INVENTORY_BROWSER_STATIC'):
        app.static_folder = os.environ['INVENTORY_BROWSER_STATIC']
    client = app.test_client(); client.post('/api/login', headers=H, json={'password': 'ui-test'})
    def location(name, code, parent=None):
        return client.post('/api/locations', headers=H, json=dict(id=uid(),name=name,code=code,parent_id=parent)).json
    cabinet = location('工作室', 'ROOM')
    box = location('电子元件柜', 'A', cabinet['id'])
    drawer = location('开发板抽屉', 'A01', box['id'])
    shelf = location('书架', 'BOOK', cabinet['id'])
    def upload(seed):
        result = client.post('/api/photos', headers=H, data={'photo':(io.BytesIO(picture(seed)),f'{seed}.jpg')})
        assert result.status_code in (200,201), result.json
        return result.json['id']
    photos = [upload(seed) for seed in range(12)]
    while app.run_photo_job(): pass
    def item(name, photo, loc, category='数码设备/配件'):
        result = client.post('/api/items',headers=H,json=dict(id=uid(),operation_id=uid(),name=name,photos=[photo],location_id=loc,
            quantity=1,precision='exact',unit='件',category=category,model='',notes='',condition='usable',identity='confirmed'))
        assert result.status_code in (200,201), result.json
        return result.json
    known = item('USB-C 扩展坞', photos[0], drawer['id'])
    linked = item('多功能读卡器', photos[1], drawer['id'])
    book = item('设计中的设计', photos[2], shelf['id'], '书籍与资料/书籍')
    supply = item('备用干燥剂', photos[3], box['id'], '生活用品/耗材')
    batch = client.post('/api/batches',headers=H,json=dict(id=uid(),photos=[photos[0],photos[1],*photos[4:8]],location_id=drawer['id'])).json
    batch = client.post(f'/api/batches/{batch["id"]}/manual',headers=H).json
    def candidate(name, ids, **extra):
        return dict(id=uid(),name=name,photos=ids,location_id=drawer['id'],quantity=1,precision='exact',unit='件',
            category='电子元器件/开发板',model='',notes='',condition='untested',identity='pending',selected=False,saved=False,**extra)
    normal = candidate('ESP32 开发板', [photos[4]])
    partial = candidate('USB-C 配件与转接头', [photos[0],photos[5]])
    locked = candidate('两袋跳线', [photos[6],photos[7]], quantity_locked=True)
    locked.update(quantity=None,precision='unknown',unit='袋')
    fully = candidate('多功能读卡器', [photos[1]])
    rows = [normal, partial, locked, fully]
    # Trusted recognizer result fixture; backend independently tests quantity provenance.
    with app.app_context():
        app.db().execute('UPDATE batches SET candidates=? WHERE id=?',(json.dumps(rows,ensure_ascii=False),batch['id']));app.db().commit()
    processing = client.post('/api/batches',headers=H,json=dict(id=uid(),photos=photos[8:10],location_id=box['id'])).json
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port not in (8765,8767)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    ARTIFACTS.mkdir(parents=True,exist_ok=True)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get('CHROME_PATH',CHROME),headless=True)
            page = browser.new_page(viewport={'width':390,'height':844},is_mobile=True)
            retired_requests=[];page.on('request',lambda request:retired_requests.append(request.url) if '/api/projects' in request.url or '/availability' in request.url else None)
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.on('console',lambda msg: errors.append(msg.text) if msg.type=='error' and 'Content Security Policy' in msg.text else None)
            page.goto(f'http://127.0.0.1:{server.server_port}')
            page.locator('#password').fill('ui-test');page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()
            def shot(name):
                page.evaluate("$('toast').classList.add('hidden')")
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), name
                for width in [390,1280]:
                    page.set_viewport_size({'width':width,'height':900 if width==1280 else 844})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), name
                    # A screenshot must not race lazy image loading or modal animation.
                    page.evaluate('''async () => {await Promise.all([...document.images]
                      .filter(img=>img.getClientRects().length).map(img=>{
                        img.loading='eager'; return img.decode().catch(()=>{});
                      }));}''')
                    page.screenshot(path=str(ARTIFACTS/f'{name}-{width}.png'),full_page=not page.locator('dialog[open]').count(),animations='disabled')
                page.set_viewport_size({'width':390,'height':844})
            assert page.locator('nav button').count()==4
            assert page.locator('#view-projects,#item-stock').count()==0
            expect(page.locator('#tab-review-badge')).to_have_text('3')
            expect(page.locator('[data-review-select]')).to_have_count(3)
            expect(page.locator(f'[data-existing-item="{linked["id"]}"]')).to_be_visible()
            expect(page.locator('.proc-card')).to_contain_text('排队中')
            shot('review')
            page.locator(f'[data-existing-item="{linked["id"]}"]').click()
            expect(page.locator('#edit-name')).to_have_value('多功能读卡器')
            page.locator('#close-detail').click()
            page.locator(f'[data-review-open="{locked["id"]}"]').click()
            expect(page.locator('#review-quantity')).to_be_disabled()
            expect(page.locator('#review-unit')).to_be_enabled()
            expect(page.locator('#review-one')).to_be_enabled()
            for button in page.locator('#review-precision-segments button').all(): expect(button).to_be_enabled()
            shot('quantity-locked')
            page.locator('#review-one').click()
            page.locator('#review-quantity').fill('7')
            page.locator('#review-unit').fill('个')
            page.locator('#review-close').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            page.locator(f'[data-review-open="{normal["id"]}"]').click()
            shot('candidate')
            page.locator('#review-name').fill('ESP32-S3 开发板')
            page.locator('#review-location-picker').click()
            page.locator('#location-picker-search').fill('A01')
            expect(page.locator('[data-pick-location]')).to_have_count(1)
            shot('location-picker')
            page.locator('[data-pick-location]').click()
            page.route('**/api/batches/'+batch['id'],lambda route:route.abort() if route.request.method=='PUT' else route.continue_())
            page.locator('#review-close-footer').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            expect(page.locator('#batch-feedback')).to_contain_text('修改已保留在本机')
            page.unroute('**/api/batches/'+batch['id'])
            page.locator(f'[data-review-open="{normal["id"]}"]').click()
            expect(page.locator('#review-name')).to_have_value('ESP32-S3 开发板')
            page.locator('#review-close-footer').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            page.wait_for_function('() => !reviewDirty.size')
            assert client.get(f'/api/batches/{batch["id"]}').json['candidates'][0]['name']=='ESP32-S3 开发板'
            # Selection persists across a reload; badge remains the pending candidate count.
            page.locator(f'[data-review-select="{normal["id"]}"]').check()
            page.locator(f'[data-review-select="{partial["id"]}"]').check()
            expect(page.locator('#review-selected')).to_have_text('已选 2 件')
            shot('multiselect')
            page.reload();expect(page.locator('#review-selected')).to_have_text('已选 2 件')
            page.locator('#review-merge').click()
            expect(page.locator('#review-dialog')).to_be_visible()
            expect(page.locator('#review-precision')).to_have_value('unknown')
            expect(page.locator('.candidate-photos img')).to_have_count(3)
            page.locator('#review-split').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            split = page.locator('[data-review-open]').filter(has_text='拆分')
            split.click()
            page.once('dialog',lambda d:d.accept());page.locator('#review-delete').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            # Inventory layout and the detail's retained enrichment features.
            page.locator('nav [data-view=find]').click();shot('inventory')
            page.locator(f'#inventory-grid [data-item="{book["id"]}"]').click()
            expect(page.locator('#edit-save')).to_be_disabled()
            expect(page.locator('#book-panel')).to_be_visible()
            expect(page.locator('#attribute-panel')).to_be_visible()
            expect(page.locator('#completion-panel')).not_to_have_attribute('open','')
            shot('item')
            page.locator('#edit-name').fill('设计中的设计（第二版）')
            expect(page.locator('#edit-save')).to_be_enabled()
            # A concurrent update must keep our edits and offer an explicit rebase.
            latest=client.get(f'/api/items/{book["id"]}').json
            external=client.put(f'/api/items/{book["id"]}',headers=H,json={**latest,'model':'外部补充版本','version':latest['version'],'operation_id':uid(),'reason':'模拟另一端修改'})
            assert external.status_code==200
            page.locator('#edit-save').click();expect(page.locator('#edit-conflict')).to_be_visible()
            expect(page.locator('#edit-name')).to_have_value('设计中的设计（第二版）')
            page.locator('#edit-rebase').click();expect(page.locator('#edit-conflict')).not_to_be_visible()
            expect(page.locator('#edit-model')).to_have_value('外部补充版本')
            expect(page.locator('#edit-name')).to_have_value('设计中的设计（第二版）')
            page.locator('#edit-save').click();expect(page.locator('#detail-dialog')).not_to_be_visible()
            assert client.get(f'/api/items/{book["id"]}').json['name']=='设计中的设计（第二版）'
            page.locator('#open-consumables').click();shot('consumables')
            page.locator('#close-consumables').click()
            page.locator('nav [data-view=locations]').click();shot('locations')
            rootrow = page.locator(f'[data-browse="{cabinet["id"]}"]')
            expect(rootrow.locator('.loc-count')).to_have_text('4')
            rootpadding=rootrow.evaluate('(el)=>parseFloat(getComputedStyle(el).paddingLeft)')
            childpadding=page.locator(f'[data-browse="{drawer["id"]}"]').evaluate('(el)=>parseFloat(getComputedStyle(el).paddingLeft)')
            assert childpadding > rootpadding, (rootpadding,childpadding)
            page.locator(f'[data-manage-location="{drawer["id"]}"]').click()
            expect(page.locator('#location-edit-dialog')).to_be_visible();shot('location-detail')
            page.locator('#location-detail-print').click();shot('labels')
            page.locator('#close-label').click();page.locator('#location-edit-close').click()
            rootrow.click();expect(page.locator('.item-card')).to_have_count(4)
            page.reload();expect(page.locator('#filter-location')).to_have_value(cabinet['id'])
            # Collection: JPEG owned bytes, draft restoration, search/create, stop and retry.
            page.locator('nav [data-view=collect]').click();shot('collect-empty')
            page.locator('#batch-location-picker').click();page.locator('#location-picker-new').click()
            page.locator('#location-name').fill('拍照测试盒');page.locator('#location-code').fill('TEST52')
            page.locator('#location-form button').click()
            expect(page.locator('#batch-location-picker')).to_contain_text('拍照测试盒')
            paths=[]
            for seed in [21,22]:
                path=Path(temp)/f'capture-{seed}.jpg';path.write_bytes(picture(seed));paths.append(str(path))
            page.locator('#batch-files').set_input_files(paths)
            expect(page.locator('#batch-photo-draft img')).to_have_count(2)
            page.locator('#batch-files').set_input_files(paths[:1]);expect(page.locator('#batch-photo-draft img')).to_have_count(2)
            page.locator('#batch-note').fill('一袋新的配件')
            page.evaluate('batchLocalChain');shot('collect-grid')
            page.reload();page.locator('nav [data-view=collect]').click()
            expect(page.locator('#batch-note')).to_have_value('一袋新的配件')
            expect(page.locator('#batch-photo-draft img')).to_have_count(2)
            transfers=[];held=[]
            def hold_second(route):
                transfers.append(route.request.url)
                if len(transfers)==2:held.append(route)
                else:route.continue_()
            page.route('**/api/photos',hold_second)
            page.locator('#batch-start').click()
            expect(page.locator('#batch-progress-label')).to_contain_text('1/2')
            shot('upload-progress')
            page.locator('#batch-stop').click()
            expect(page.locator('#batch-upload-status')).to_contain_text('已停止')
            expect(page.locator('#batch-start')).to_contain_text('已传 1/2')
            for route in held:
                try:route.abort()
                except Exception:pass
            page.unroute('**/api/photos')
            page.locator('#batch-start').click();expect(page.locator('#view-batch')).to_be_visible()
            expect(page.locator('#global-draft')).not_to_be_visible()
            newbatch=client.get('/api/batches').json[0]
            assert newbatch['note']=='一袋新的配件'
            with page.expect_response(lambda r:r.url.endswith('/manual') and r.request.method=='POST'):
                page.locator(f'[data-manual="{newbatch["id"]}"]').click()
            current=client.get(f'/api/batches/{newbatch["id"]}').json
            rowid=current['candidates'][0]['id']
            page.locator(f'[data-review-open="{rowid}"]').click()
            page.locator('#review-one').click();page.locator('#review-confirm').click()
            expect(page.locator('#review-dialog')).not_to_be_visible()
            assert client.get(f'/api/items/{rowid}').status_code==200
            assert not retired_requests,retired_requests
            assert not errors, errors
            browser.close()
            print('PASS: 390/1280 screenshots, navigation, badge/linked/partial, quantity lock, draft sync/reload, merge/split/delete, item save, ISBN/attributes/completion/consumables entries, location totals/filter/QR, JPEG draft/dedup, stop/retry, commit')
    finally:
        server.shutdown()
