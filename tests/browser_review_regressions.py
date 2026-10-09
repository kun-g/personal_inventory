"""PR #59 review regressions, served only from a fresh temporary inventory."""
import io
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H,uid

CHROME='/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
logging.getLogger('werkzeug').setLevel(logging.ERROR)
with tempfile.TemporaryDirectory(prefix='review59-') as tmp:
    app=create_app(Path(tmp)/'data',password='test',testing=True)
    client=app.test_client();client.post('/api/login',headers=H,json={'password':'test'})
    loc=client.post('/api/locations',headers=H,json={'id':uid(),'name':'回归测试盒','code':'R59'}).json['id']
    photos=[]
    for n in range(15):
        out=io.BytesIO();Image.new('RGB',(80,80),(n*15,65,95)).save(out,'JPEG')
        photos.append(client.post('/api/photos',headers=H,data={'photo':(io.BytesIO(out.getvalue()),'test.jpg')}).json['id'])
    while app.run_photo_job():pass
    def batch(indices,manual=True):
        value=client.post('/api/batches',headers=H,json={'id':uid(),'location_id':loc,'photos':[photos[i] for i in indices]}).json
        return client.post('/api/batches/'+value['id']+'/manual',headers=H).json if manual else value
    b=batch([1,2]);queue=batch([3],False)
    inventory=client.post('/api/items',headers=H,json={'id':uid(),'operation_id':uid(),'location_id':loc,'name':'照片并发测试','photos':[photos[0]],'precision':'exact','quantity':1,'unit':'件'}).json
    linked=batch([0]);orphan=batch([0,4])
    orphan=client.put('/api/batches/'+orphan['id'],headers=H,json={'version':orphan['version'],'candidates':orphan['candidates'][1:]}).json
    server=make_server('127.0.0.1',0,app,threaded=True);assert server.server_port not in (8765,8767)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.environ.get('CHROME_PATH',CHROME),headless=True)
            page=browser.new_page(viewport={'width':390,'height':844})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(f'http://127.0.0.1:{server.server_port}')
            page.locator('#password').fill('test');page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()
            rid=b['candidates'][0]['id']
            # Incomplete numeric draft cannot block another batch's queued -> ready update.
            page.locator(f'[data-review-open="{rid}"]').click()
            page.locator('#review-quantity').fill('')
            page.keyboard.press('Escape');expect(page.locator('#review-dialog')).not_to_be_visible()
            ready=client.post('/api/batches/'+queue['id']+'/manual',headers=H).json
            expect(page.locator(f'[data-review-open="{ready["candidates"][0]["id"]}"]')).to_be_visible(timeout=12000)
            page.locator(f'[data-review-open="{rid}"]').click()
            expect(page.locator('#review-quantity')).to_have_value('')
            page.locator('#review-quantity').fill('7')
            # A hanging draft PUT must not hold the sheet open or prevent reopening it.
            held=[]
            def hold(route):
                if route.request.method=='PUT':held.append(route)
                else:route.continue_()
            page.route('**/api/batches/'+b['id'],hold)
            page.locator('#review-close-footer').click()
            expect(page.locator('#review-dialog')).not_to_be_visible(timeout=1000)
            page.locator(f'[data-review-open="{rid}"]').click()
            expect(page.locator('#review-quantity')).to_have_value('7')
            page.keyboard.press('Escape');expect(page.locator('#review-dialog')).not_to_be_visible(timeout=1000)
            assert page.evaluate("async id=>(await store('draft','readonly',s=>s.get('batch-review:'+id))).candidates[0].quantity",b['id'])==7
            for route in held:route.continue_()
            page.unroute('**/api/batches/'+b['id'])
            page.wait_for_function('() => !reviewDirty.size')
            # Stale local drafts are discarded once, including their IndexedDB record.
            page.locator(f'[data-review-open="{rid}"]').click();page.locator('#review-quantity').fill('')
            page.keyboard.press('Escape');expect(page.locator('#review-dialog')).not_to_be_visible()
            current=client.get('/api/batches/'+b['id']).json
            current['candidates'][0]['name']='另一端修改'
            assert client.put('/api/batches/'+b['id'],headers=H,json={'version':current['version'],'candidates':current['candidates']}).status_code==200
            page.evaluate('window.toastLog=[];const oldToast=toast;toast=(s)=>{toastLog.push(s);oldToast(s)}')
            page.locator('#review-refresh').click()
            page.wait_for_function("async id=>!(await store('draft','readonly',s=>s.get('batch-review:'+id)))",arg=b['id'])
            page.evaluate('loadBatchList()');page.evaluate('loadBatchList()')
            assert page.evaluate("toastLog.filter(s=>s?.includes('批次已由其他操作更新')).length")==1
            # Server regrouping is used by both UI operations and preserves a trusted lock.
            for row in b['candidates']:page.locator(f'[data-review-select="{row["id"]}"]').check()
            page.locator('#review-merge').click();expect(page.locator('#review-dialog')).to_be_visible()
            page.locator('#review-one').click();page.locator('#review-quantity').fill('9');page.locator('#review-unit').fill('个')
            page.locator('#review-close-footer').click();page.wait_for_function('() => !reviewDirty.size')
            current=client.get('/api/batches/'+b['id']).json
            assert len(current['candidates'])==1
            row=current['candidates'][0]
            assert (row['quantity_locked'],row['quantity'],row['unit'])==(True,9,'个')
            assert row['source_candidate_ids']==[r['id'] for r in b['candidates']]
            page.reload();page.locator(f'[data-review-open="{row["id"]}"]').click()
            expect(page.locator('#review-quantity')).to_have_value('9');expect(page.locator('#review-unit')).to_be_enabled()
            page.locator('#review-split').click();expect(page.locator('#review-dialog')).not_to_be_visible()
            current=client.get('/api/batches/'+b['id']).json
            assert len(current['candidates'])==2 and all(r['quantity_locked'] for r in current['candidates'])
            # Both linked candidates and orphan links can be dismissed without deleting inventory.
            page.locator(f'[data-dismiss-candidate="{linked["candidates"][0]["id"]}"]').click()
            expect(page.locator(f'[data-review-batch="{linked["id"]}"]')).to_have_count(0)
            page.locator(f'[data-review-batch="{orphan["id"]}"] [data-dismiss-item]').click()
            expect(page.locator('[data-dismiss-item]')).to_have_count(0)
            page.reload();expect(page.locator('[data-dismiss-candidate],[data-dismiss-item]')).to_have_count(0)
            assert client.get('/api/items/'+inventory['id']).json['photos']==[photos[0]]
            # Baseline A + local B + remote C rebases to A+C+B, and all photos save.
            page.locator('nav [data-view=find]').click();page.locator(f'#inventory-grid [data-item="{inventory["id"]}"]').click()
            page.evaluate("id=>{editPhotos.push({id});photoEditChanged()}",photos[5])
            current=client.get('/api/items/'+inventory['id']).json
            updated=client.put('/api/items/'+inventory['id'],headers=H,json={**current,'photos':[photos[0],photos[6]],'operation_id':uid(),'reason':'另一端新增照片'})
            assert updated.status_code==200
            page.locator('#edit-save').click();expect(page.locator('#edit-conflict')).to_be_visible()
            page.locator('#edit-rebase').click();expect(page.locator('#detail-photos img')).to_have_count(3)
            assert set(page.evaluate('editPhotos.map(p=>p.id)'))=={photos[0],photos[5],photos[6]}
            page.locator('#edit-save').click();expect(page.locator('#detail-dialog')).not_to_be_visible()
            assert set(client.get('/api/items/'+inventory['id']).json['photos'])=={photos[0],photos[5],photos[6]}
            # Over-limit concurrent additions stay visible; saving waits for explicit removal.
            page.locator(f'#inventory-grid [data-item="{inventory["id"]}"]').click()
            page.evaluate("id=>{editPhotos.push({id});photoEditChanged()}",photos[14])
            current=client.get('/api/items/'+inventory['id']).json
            remote=current['photos']+photos[7:12]
            assert len(remote)==8
            assert client.put('/api/items/'+inventory['id'],headers=H,json={**current,'photos':remote,'operation_id':uid(),'reason':'另一端补齐8张'}).status_code==200
            page.locator('#edit-save').click();expect(page.locator('#edit-conflict')).to_be_visible()
            page.locator('#edit-rebase').click();expect(page.locator('#detail-photos img')).to_have_count(9)
            expect(page.locator('#edit-save')).to_be_disabled();expect(page.locator('#edit-save-status')).to_contain_text('超过 8 张')
            assert set(page.evaluate('editPhotos.map(p=>p.id)'))==set(remote+[photos[14]])
            page.locator('[data-edit-remove="0"]').click();expect(page.locator('#edit-save')).to_be_enabled()
            page.locator('#edit-save').click();expect(page.locator('#detail-dialog')).not_to_be_visible()
            assert set(client.get('/api/items/'+inventory['id']).json['photos'])==set(remote[1:]+[photos[14]])
            assert not errors,errors
            browser.close()
            print('PASS: incomplete draft polling, stalled PUT/Esc/local draft, stale draft purge, trusted merge/split/manual quantity, linked/orphan dismissal, concurrent photo rebase and explicit 9-photo conflict')
    finally:server.shutdown()
