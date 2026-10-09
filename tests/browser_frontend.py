"""Codex frontend experiment: isolated end-to-end workflow and 390px artifacts.
Run: .venv/bin/python tests/browser_frontend.py
No production inventory, external AI or fixed server ports are used.
"""
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'artifacts' / 'kun-g' / 'ui-codex'
CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
H = {'X-Inventory-Client': 'web'}
NAMES = ['ESP32 开发板', '无线降噪耳机', '随身手记', '陶瓷咖啡杯', '便携机械键盘', '亚麻衬衫', '数显万用表', '桌面小音箱', '杜邦线组合', '电子元件收纳盒']
CATEGORIES = ['开发板与模块/开发板', '数码设备/音频', '书籍与资料/书籍', '厨房与餐具/水杯', '电脑与配件/外设', '衣物/上装', '电子工具与耗材/工具', '数码设备/音频', '电子工具与耗材/耗材', '日用与家居/收纳']


def picture(n, path):
    image = Image.new('RGB', (480, 400), (230-n, 225-n, 214-n))
    d = ImageDraw.Draw(image)
    if n in (0, 8):
        d.rounded_rectangle((133, 63, 346, 337), 15, fill='#275f56')
        for y in range(84, 325, 21):
            d.rectangle((121, y, 142, y+9), fill='#b1ac95'); d.rectangle((336, y, 357, y+9), fill='#b1ac95')
        d.rounded_rectangle((177, 99, 303, 234), 5, fill='#b6bdb7')
        d.rectangle((193, 252, 289, 305), fill='#292c29')
        d.text((194, 145), 'ESP32', fill='#344640')
    elif n in (1, 7):
        d.arc((126, 73, 354, 310), 180, 355, fill='#353c37', width=32)
        d.rounded_rectangle((109, 179, 180, 310), 25, fill='#626c60')
        d.rounded_rectangle((301, 179, 372, 310), 25, fill='#626c60')
    elif n == 2:
        d.rounded_rectangle((128, 65, 339, 330), 6, fill='#9a5d39')
        d.line((146, 66, 146, 327), fill='#734c33', width=4)
        d.rectangle((327, 65, 334, 330), fill='#392e24')
        d.text((181, 123), 'FIELD NOTES', fill='#dac3a1')
    elif n == 3:
        d.ellipse((268, 134, 377, 256), outline='#b46b46', width=25)
        d.rounded_rectangle((125, 120, 310, 300), 38, fill='#c8875b')
        d.ellipse((125, 105, 310, 153), fill='#754837')
        d.ellipse((136, 113, 299, 142), fill='#422f23')
    elif n == 4:
        d.rounded_rectangle((50, 121, 429, 275), 14, fill='#666d61')
        for y in range(135, 233, 29):
            for x in range(66, 414, 28):d.rounded_rectangle((x, y, x+23, y+22), 4, fill='#d9d8c6')
        d.rounded_rectangle((158, 249, 312, 264), 4, fill='#cfbca0')
    elif n == 5:
        d.polygon([(179, 75),(119, 101),(57, 211),(112, 242),(158, 178),(140, 336),(339, 336),(322, 178),(367, 242),(424, 211),(362, 101),(300, 75)], fill='#afb999')
        d.polygon([(179,75),(241,126),(218,152),(181,115)], fill='#829879')
        d.polygon([(300,75),(241,126),(264,152),(298,115)], fill='#829879')
        d.line((241,127,241,336), fill='#829879', width=3)
    elif n == 6:
        d.rounded_rectangle((137, 48, 343, 348), 28, fill='#d49741')
        d.rounded_rectangle((164, 77, 315, 147), 6, fill='#748b70')
        d.text((190, 98), '3.30 V', fill='#213329')
        d.ellipse((179, 188, 302, 311), fill='#373c35')
        d.line((238,244,270,210), fill='#b3b6a7', width=9)
    else:
        d.rounded_rectangle((73, 105, 408, 317), 22, fill='#96a189')
        for x in range(98, 390, 73):
            for y in (130,215):d.rounded_rectangle((x,y,x+56,y+60),8,fill='#d2d5c2')
    image.save(path)


def width_ok(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'horizontal overflow'
    if page.locator('.sheet:not(.hidden)').count():
        assert page.locator('.sheet:not(.hidden)').evaluate('(el)=>el.scrollWidth<=el.clientWidth')


with tempfile.TemporaryDirectory(prefix='inventory-frontend-') as temp:
    app = create_app(Path(temp) / 'data', password='frontend-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'frontend-test'})
    def loc(name, code, parent=None):
        r = client.post('/api/locations', headers=H, json={'id': str(uuid.uuid4()), 'name': name, 'code': code, 'parent_id': parent})
        assert r.status_code == 201, r.json
        return r.json
    cabinet = loc('书房收纳柜', 'A')
    box = loc('电子工具盒', 'A01', cabinet['id'])
    shelf = loc('书桌右侧', 'D01')
    def recognize(paths, *args, **kwargs):
        return [dict(name=NAMES[i], category=CATEGORIES[i], model='ESP32-WROOM-32' if i == 0 else '', notes='需核对', photo_indices=[i+1]) for i in range(len(paths))]
    app.config['GROUP_RECOGNIZER'] = recognize
    paths=[]
    for n in range(10):
        path=Path(temp)/f'item-{n}.png';picture(n,path);paths.append(str(path))
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    threading.Thread(target=server.serve_forever, daemon=True).start()
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844}, is_mobile=True)
        page = context.new_page(); errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        base=f'http://127.0.0.1:{server.server_port}'
        page.goto(base)
        page.locator('#password').fill('frontend-test');page.locator('#login-form button').click()
        expect(page.locator('#view-find')).to_be_visible()
        page.locator('nav [data-view=collect]').click()
        # Inline creation returns to the draft and preselects the location.
        page.locator('#collect-location').click()
        page.locator('#parent-location').select_option(box['id'])
        page.locator('#location-name').fill('开发板分格');page.locator('#location-code').fill('A03')
        page.locator('#location-form button').click()
        expect(page.locator('#location-create-dialog')).to_be_hidden()
        expect(page.locator('#batch-location')).not_to_have_value('')
        page.locator('#batch-files').set_input_files(paths)
        expect(page.locator('#batch-photo-draft img')).to_have_count(10)
        note='  抽屉里的一批物品，先核对型号。  '
        page.locator('#batch-note').fill(note);page.evaluate('batchLocalChain')
        assert page.evaluate("async()=>{const m=await store('draft','readonly',s=>s.get('batch-upload'));return (await Promise.all(m.photos.map(p=>store('draft','readonly',s=>s.get(p.draftKey))))).every(p=>p.bytes.byteLength>0)}")
        width_ok(page)
        page.evaluate('updatePhotoPreviews()');page.wait_for_load_state('networkidle');page.locator('#toast').wait_for(state='hidden');page.screenshot(path=str(OUT/'01-collect.png'),full_page=False)
        uploads=[]
        def interrupted(route):
            uploads.append(route.request.url)
            if len(uploads)==5:route.abort('internetdisconnected')
            else:route.continue_()
        page.route('**/api/photos',interrupted)
        page.locator('#batch-start').click()
        expect(page.locator('#batch-upload-status')).to_contain_text('草稿已保留')
        page.reload();expect(page.locator('#view-collect')).to_be_visible()
        expect(page.locator('#batch-photo-draft img')).to_have_count(10)
        expect(page.locator('#batch-note')).to_have_value(note)
        # Save the batch, lose its response, and retry without creating a second batch.
        submissions=[]
        def lost_batch(route):
            if route.request.method!='POST':return route.continue_()
            submissions.append(route.request.post_data_json)
            if len(submissions)==1:
                assert route.fetch().status==201
                route.abort()
            else:route.continue_()
        page.route('**/api/batches',lost_batch)
        page.locator('#batch-start').click();expect(page.locator('#batch-upload-status')).to_contain_text('草稿已保留')
        page.locator('#batch-start').click();expect(page.locator('#view-batch')).to_be_visible()
        assert submissions[0]==submissions[1]
        assert len(client.get('/api/batches').json)==1
        while app.run_photo_job():pass
        while app.run_batch_job():pass
        page.locator('#review-refresh').click();expect(page.locator('.review-row')).to_have_count(10)
        page.evaluate('updatePhotoPreviews()');page.wait_for_load_state('networkidle');page.locator('#toast').wait_for(state='hidden');page.screenshot(path=str(OUT/'02-review.png'),full_page=False);width_ok(page)
        # Inline candidate fields survive close and reload; quantity is visible without expanding.
        page.locator('[data-review-open]').first.click()
        expect(page.locator('#review-quantity')).to_be_visible()
        # A poll completing after opening the editor must preserve its object reference.
        page.evaluate('loadBatchList()')
        page.locator('#review-quantity').fill('3')
        page.locator('#review-model').fill('ESP32-WROOM-32')
        page.locator('#review-close').click()
        page.evaluate('flushReviewDrafts()')
        page.reload();expect(page.locator('#view-batch')).to_be_visible()
        page.locator('[data-review-open]').first.click()
        expect(page.locator('#review-quantity')).to_have_value('3')
        page.go_back();expect(page.locator('#review-dialog')).to_be_hidden()
        for i in range(8):page.locator('[data-review-select]').nth(i).check()
        page.evaluate('flushReviewDrafts()')
        page.reload();expect(page.locator('[data-review-select]:checked')).to_have_count(8)
        def lost_commit(route):
            assert route.fetch().status==200
            route.abort()
        page.route('**/api/batches/*/commit',lost_commit,times=1)
        page.locator('#review-commit').dblclick()
        expect(page.locator('#batch-feedback')).to_contain_text('8 条已入库')
        expect(page.locator('[data-review-select]')).to_have_count(2)
        saved=client.get('/api/items').json
        assert len(saved)==8
        assert next(i for i in saved if i['name']==NAMES[0])['quantity']==3
        page.locator('nav [data-view=find]').click()
        expect(page.locator('.item-card')).to_have_count(8)
        page.evaluate('updatePhotoPreviews()');page.wait_for_load_state('networkidle');page.locator('#toast').wait_for(state='hidden');page.screenshot(path=str(OUT/'03-inventory.png'),full_page=False);width_ok(page)
        page.locator('#search').fill('ESP32-WROOM');expect(page.locator('.item-card')).to_have_count(1)
        page.locator('.item-card').click()
        expect(page.locator('#detail-dialog')).to_be_visible();width_ok(page)
        page.evaluate('updatePhotoPreviews()');page.wait_for_load_state('networkidle');page.locator('#toast').wait_for(state='hidden');page.screenshot(path=str(OUT/'04-detail.png'),full_page=False)
        # Item conflict preserves edits, refreshes the version only on explicit recovery.
        item=next(i for i in saved if i['name']==NAMES[0])
        page.locator('#edit-name').fill('ESP32 · 已核对型号')
        updated=client.put('/api/items/'+item['id'],headers=H,json={**item,'name':'另一端修改','operation_id':str(uuid.uuid4()),'reason':'并发测试'})
        assert updated.status_code==200,updated.json
        page.locator('#edit-save').click();expect(page.locator('#edit-conflict')).to_be_visible()
        expect(page.locator('#edit-name')).to_have_value('ESP32 · 已核对型号')
        page.locator('#edit-rebase').click();expect(page.locator('#edit-conflict')).to_be_hidden()
        page.locator('#edit-save').click();expect(page.locator('#detail-dialog')).to_be_hidden()
        # Photos use owned IndexedDB bytes before upload and follow one item edit transaction.
        page.locator('.item-card').click()
        page.locator('[data-edit-remove]').first.click()
        page.locator('#edit-album-input').set_input_files(paths[9])
        expect(page.locator('#detail-photos img')).to_have_count(1)
        assert page.evaluate("async()=>{const p=editPhotos.find(p=>p.draftKey);return !!(await store('draft','readonly',s=>s.get(p.draftKey))).bytes.byteLength}")
        page.locator('#edit-save').click();expect(page.locator('#detail-dialog')).to_be_hidden()
        changed=next(i for i in client.get('/api/items').json if i['id']==item['id'])
        assert changed['version']==item['version']+3 and len(changed['photos'])==1
        page.locator('nav [data-view=locations]').click();width_ok(page)
        page.evaluate('updatePhotoPreviews()');page.wait_for_load_state('networkidle');page.locator('#toast').wait_for(state='hidden');page.screenshot(path=str(OUT/'05-locations.png'),full_page=False)
        page.locator(f'[data-label="{box["id"]}"]').click();expect(page.locator('#print-area img')).to_have_count(1)
        width_ok(page);page.go_back();expect(page.locator('#label-dialog')).to_be_hidden()
        # Scanning a parent includes child inventory and preselects capture.
        page.goto(base+'/?location='+cabinet['id'])
        expect(page.locator('.item-card')).to_have_count(8)
        page.locator('#collect-here').click();expect(page.locator('#view-collect')).to_be_visible()
        expect(page.locator('#batch-location')).to_have_value(cabinet['id'])
        # Batch version conflict keeps local content in a durable recovery record.
        page.locator('nav [data-view=batch]').click();page.locator('[data-review-open]').first.click()
        page.locator('#review-name').fill('本机尚未提交的修改')
        page.evaluate('clearTimeout(reviewTimer)')
        batch=client.get('/api/batches').json[0]
        response=client.put('/api/batches/'+batch['id'],headers=H,json={'version':batch['version'],'candidates':batch['candidates']})
        assert response.status_code==200,response.json
        page.evaluate('flushReviewDrafts()')
        expect(page.locator('#review-name')).to_have_value('本机尚未提交的修改')
        page.locator('#review-close').click();page.locator('#review-refresh').click()
        expect(page.locator('#review-recovery')).to_be_visible()
        assert page.evaluate("async()=>{const d=await store('draft','readonly',s=>s.get('batch-conflict:'+reviewBatches[0].id));return d.candidates.some(r=>r.name==='本机尚未提交的修改')}")
        page.set_viewport_size({'width':1365,'height':900})
        for view in ('find','collect','batch','locations'):
            page.locator(f'nav [data-view={view}]').click();width_ok(page)
        assert not errors,errors
        browser.close()
    server.shutdown()
print('PASS: collection retry, durable bytes, review, eight-item commit, conflicts, photo edits, locations, responsive widths; screenshots:',OUT)
