"""Legacy capture/editor compatibility regression against isolated data.
The hidden legacy form is entered explicitly; new collection flow is in browser_batch.py.
"""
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
from inventory.models.fake import FakeVisionModel

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT/'artifacts'
ARTIFACTS.mkdir(exist_ok=True)
CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'

with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp)/'data', password='browser-test', testing=True)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    image = Path(temp)/'part.png'
    Image.new('RGB',(300,200),(50,90,65)).save(image)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH',CHROME), headless=True)
        context = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,device_scale_factor=1)
        page = context.new_page()
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(base)
        page.locator('#password').fill('browser-test')
        page.locator('#login-form button').click()
        expect(page.locator('#shell')).to_be_visible()
        # Wait for start() to finish its initial navigation before entering legacy capture.
        expect(page.locator('#view-batch')).to_be_visible()
        page.evaluate("switchView('capture')")
        page.locator('#new-location-shortcut').click()
        page.locator('#location-name').fill('测试元件盒')
        page.locator('#location-code').fill('A01')
        page.locator('#location-form button').click()
        expect(page.locator('#view-capture')).to_be_visible()
        page.evaluate("switchView('capture')")
        expect(page.locator('#view-capture')).to_be_visible()
        expect(page.locator('#capture-location')).not_to_have_value('')
        page.screenshot(path=str(ARTIFACTS/'mobile-capture.png'),full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.locator('#album-input').set_input_files(str(image))
        page.locator('#item-name').fill('测试开发板')
        page.locator('#one-item').click()
        expect(page.locator('#draft-status')).to_have_text('草稿已保存在本机')
        page.reload()
        expect(page.locator('#view-batch')).to_be_visible()
        page.evaluate("switchView('capture')")
        expect(page.locator('#item-name')).to_have_value('测试开发板')
        expect(page.locator('#photo-preview img')).to_have_count(1)
        page.locator('#save-item').click()
        expect(page.locator('#total-count')).to_have_text('1')
        expect(page.locator('#queue-count')).to_have_text('0')
        # Simulate network failure without destroying local draft or upload queue.
        page.route('**/api/photos',lambda route:route.abort())
        page.locator('#album-input').set_input_files(str(image))
        page.locator('#item-name').fill('断网保留的元件')
        page.locator('#save-item').click()
        expect(page.locator('#queue-count')).to_have_text('1')
        expect(page.locator('#queue-list')).to_contain_text('连接中断')
        page.reload()
        expect(page.locator('#view-batch')).to_be_visible()
        page.evaluate("switchView('capture')")
        expect(page.locator('#queue-count')).to_have_text('1')
        expect(page.locator('#capture-location')).not_to_have_value('')
        page.unroute('**/api/photos')
        page.locator('#retry-all').click()
        expect(page.locator('#total-count')).to_have_text('2')
        expect(page.locator('#queue-count')).to_have_text('0')
        page.locator('nav [data-view=find]').click()
        page.locator('#search').fill('测试开发板')
        expect(page.locator('.item-card')).to_have_count(1)
        page.locator('.item-card').click()
        app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: dict(name='AI 测试候选',category='模块',model='AI-TEST',evidence='<script>仅为文字</script>',uses='实验',uncertainty='需核对丝印',confidence='low'))
        while app.run_photo_job():
            pass
        while app.run_recognition_job():
            pass
        expect(page.locator('#apply-recognition')).to_be_visible(timeout=10000)
        page.locator('#apply-recognition').click()
        expect(page.locator('#edit-model')).to_have_value('AI-TEST')
        expect(page.locator('#edit-identity')).to_have_value('pending')
        assert page.locator('#recognition-result script').count()==0
        with app.app_context():
            assert app.db().execute('SELECT COUNT(*) FROM items WHERE model=?',('AI-TEST',)).fetchone()[0]==0
        page.screenshot(path=str(ARTIFACTS/'mobile-recognition.png'),full_page=True)
        page.locator('#edit-model').fill('TEST-BOARD-01')
        page.locator('#edit-identity-segments [data-value=confirmed]').click()
        page.locator('#edit-condition').select_option('usable')
        page.locator('#edit-reason').fill('核对包装型号')
        page.locator('#edit-save').click()
        expect(page.locator('#detail-dialog')).not_to_be_visible()
        page.locator('#search').fill('TEST-BOARD-01')
        expect(page.locator('.item-card')).to_contain_text('TEST-BOARD-01')
        # Photo editing: cancel is non-mutating; failed upload retains selection.
        page.locator('.item-card').click()
        expect(page.locator('#detail-photos img')).to_have_count(1)
        page.locator('[data-edit-remove]').click()
        expect(page.locator('#detail-photos img')).to_have_count(0)
        page.locator('#close-detail').click()
        page.locator('.item-card').click()
        expect(page.locator('#detail-photos img')).to_have_count(1)
        second=Path(temp)/'back.png'
        Image.new('RGB',(200,300),(130,30,65)).save(second)
        page.locator('#edit-album-input').set_input_files(str(second))
        expect(page.locator('#detail-photos img')).to_have_count(2)
        expect(page.locator('#recognize')).to_be_disabled()
        page.locator('#edit-unit').fill('')
        page.locator('#edit-save').click()
        expect(page.locator('#edit-save-status')).to_contain_text('单位需要检查')
        page.locator('#edit-unit').fill('件')
        held=[]
        page.route('**/api/photos',lambda route:held.append(route))
        page.locator('#edit-save').click()
        expect(page.locator('#edit-save-status')).to_contain_text('已等待',timeout=4000)
        expect(page.locator('#stop-upload')).to_be_visible()
        page.locator('#stop-upload').click()
        expect(page.locator('#edit-save-status')).to_contain_text('已停止上传')
        expect(page.locator('#detail-photos img')).to_have_count(2)
        for route in held:
            route.abort()
        page.unroute('**/api/photos')
        page.route('**/api/photos',lambda route:route.abort())
        page.locator('#edit-save').click()
        expect(page.locator('#edit-save-status')).to_contain_text('连接中断')
        expect(page.locator('#edit-save-status')).to_contain_text('保存未完成')
        expect(page.locator('#edit-save')).to_have_text('重试保存')
        page.screenshot(path=str(ARTIFACTS/'mobile-save-error.png'),full_page=True)
        assert page.locator('#edit-save-status').evaluate("el => {const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));}"), '保存失败的反馈被模态框遮挡，用户看不到错误'
        expect(page.locator('#detail-dialog')).to_be_visible()
        expect(page.locator('#detail-photos img')).to_have_count(2)
        page.unroute('**/api/photos')
        page.locator('#edit-save').click()
        expect(page.locator('#detail-dialog')).not_to_be_visible()
        page.locator('.item-card').click()
        expect(page.locator('#detail-photos img')).to_have_count(2)
        page.locator('[data-edit-remove]').first.click()
        expect(page.locator('#detail-photos img')).to_have_count(1)
        page.locator('#edit-save').click()
        expect(page.locator('#detail-dialog')).not_to_be_visible()
        page.locator('.item-card').click()
        expect(page.locator('#detail-photos img')).to_have_count(1)
        page.screenshot(path=str(ARTIFACTS/'mobile-photo-edit.png'),full_page=True)
        page.locator('[data-edit-remove]').click()
        page.locator('#edit-save').click()
        expect(page.locator('#detail-dialog')).not_to_be_visible()
        page.locator('.item-card').click()
        expect(page.locator('#detail-photos img')).to_have_count(0)
        expect(page.locator('#recognize')).to_be_disabled()
        page.locator('#close-detail').click()
        page.locator('#search').fill('')
        page.screenshot(path=str(ARTIFACTS/'mobile-inventory.png'),full_page=True)
        page.locator('nav [data-view=locations]').click()
        page.get_by_role('button',name='管理 测试元件盒').click()
        page.locator('#location-detail-print').click()
        expect(page.locator('#print-area img')).to_be_visible()
        page.wait_for_function("() => { const img=document.querySelector('#print-area img'); return img.complete && img.naturalWidth>0; }")
        page.locator('#close-label').click()
        page.locator('#location-edit-close').click()
        page.evaluate("switchView('capture')")
        # Recover a legacy queue with two expired photos using only one replacement.
        page.evaluate("""async () => {
          const id=uid();
          await store('queue','readwrite',s=>s.put({id,data:{id,operation_id:id,name:'单张补拍恢复',location_id:locations[0].id,precision:'exact',quantity:7,unit:'块'},photos:[new File([], 'lost1.jpg',{type:'image/jpeg'}),new File([], 'lost2.jpg',{type:'image/jpeg'})],uploaded:[]}));
          await processQueue();
        }""")
        expect(page.locator('#upload-status')).to_contain_text('临时文件已失效')
        page.locator('#upload-status input[data-repair]').set_input_files(str(image))
        expect(page.locator('#queue-count')).to_have_text('0')
        expect(page.locator('#total-count')).to_have_text('3')
        restored=page.evaluate("items.find(i=>i.name==='单张补拍恢复')")
        assert restored['quantity']==7 and restored['unit']=='块' and len(restored['photos'])==1
        page.set_viewport_size({'width':1365,'height':1000})
        page.screenshot(path=str(ARTIFACTS/'desktop-capture.png'),full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert not errors, errors
        print('PASS: mobile login, location, photo, draft recovery, queue retry after reload, search, edit, QR, responsive layout; no JS errors')
        browser.close()
    server.shutdown()
