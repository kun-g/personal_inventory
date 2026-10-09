"""Late structural writes cannot discard edits or close a newer review session."""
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
    for n in range(3):
        out=io.BytesIO();Image.new('RGB',(80,80),(n*15,65,95)).save(out,'JPEG')
        photos.append(client.post('/api/photos',headers=H,data={'photo':(io.BytesIO(out.getvalue()),'test.jpg')}).json['id'])
    while app.run_photo_job():pass
    def batch(indices,manual=True):
        value=client.post('/api/batches',headers=H,json={'id':uid(),'location_id':loc,'photos':[photos[i] for i in indices]}).json
        return client.post('/api/batches/'+value['id']+'/manual',headers=H).json if manual else value
    b=batch([0,1]);other=batch([2])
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

            for action in ['split','merge','delete']:
                current=client.get('/api/batches/'+b['id']).json
                row=current['candidates'][0]
                rid=row['id']
                page.locator(f'[data-review-open="{rid}"]').click()
                changed='拆分前已经填写的名称'
                page.locator('#review-name').fill(changed)
                page.locator('#review-close-footer').click()
                page.wait_for_function('() => !reviewDirty.size')
                held=[]
                def hold(route):held.append((route,route.fetch()))
                endpoint='**/api/batches/'+b['id']+('/regroup' if action!='delete' else '')
                page.route(endpoint,hold)
                if action=='merge':
                    current=client.get('/api/batches/'+b['id']).json
                    for candidate in current['candidates'][:2]:page.locator(f'[data-review-select="{candidate["id"]}"]').check()
                    page.locator('#review-merge').click()
                else:
                    page.locator(f'[data-review-open="{rid}"]').click()
                    if action=='delete':page.once('dialog',lambda dialog:dialog.accept())
                    page.locator('#review-'+action).click()
                page.wait_for_function('() => reviewSaving')
                # The request really reached the server, but its response is held.
                for _ in range(50):
                    if held:break
                    page.wait_for_timeout(20)
                assert held,action
                if action!='merge':page.keyboard.press('Escape')
                expect(page.locator('#review-dialog')).not_to_be_visible()
                page.locator(f'[data-review-open="{rid}"]').click()
                # Accept either safe policy: preserve new edits, or explicit read-only mode.
                attempted='请求挂起后新填写的名称'
                blocked=page.locator('#review-name').is_disabled()
                if blocked:
                    expect(page.locator('#review-detail-status')).to_contain_text('只读')
                    expect(page.locator('#review-close-footer')).to_be_enabled()
                    expect(page.locator('#review-name')).to_have_value(changed)
                else:
                    page.locator('#review-name').fill(attempted);page.keyboard.press('Tab')
                    page.wait_for_function("async ([id,name]) => (await store('draft','readonly',s=>s.get('batch-review:'+id))).candidates.some(r=>r.name===name)",arg=[b['id'],attempted])
                # Release only the structural response (merge first synchronizes selection).
                while held:
                    route,response=held.pop(0);route.fulfill(response=response)
                page.unroute(endpoint)
                page.wait_for_function('() => !reviewSaving')
                if not blocked:
                    local=page.evaluate("async id => (await store('draft','readonly',s=>s.get('batch-review:'+id))) || null",b['id'])
                    names=[r['name'] for r in client.get('/api/batches/'+b['id']).json['candidates']]
                    assert attempted in names or local and any(r['name']==attempted for r in local['candidates']), 'late response discarded the newer edit'
                expect(page.locator('#review-dialog')).to_be_visible()
                if action=='delete':
                    expect(page.locator('#review-detail')).to_contain_text('已更新')
                else:
                    expect(page.locator('#review-name')).to_be_enabled()
                    # Edits entered as soon as the operation completes persist at the new version.
                    page.locator('#review-name').fill(attempted)
                    page.locator('#review-close-footer').click()
                    page.wait_for_function('() => !reviewDirty.size')
                    assert next(r for r in client.get('/api/batches/'+b['id']).json['candidates'] if r['id']==rid)['name']==attempted
                    page.locator(f'[data-review-open="{rid}"]').click()
                page.keyboard.press('Escape')
                # Leave two candidates for the next action.
                if action=='merge':
                    latest=client.get('/api/batches/'+b['id']).json
                    client.post('/api/batches/'+b['id']+'/regroup',headers=H,json={'version':latest['version'],'operation_id':uid(),'action':'split','candidate_ids':[rid]})
                    page.reload();expect(page.locator('#view-batch')).to_be_visible()
            # A late response must also leave a different batch's newer editor alone.
            current=client.get('/api/batches/'+b['id']).json;rid=current['candidates'][0]['id']
            page.locator(f'[data-review-open="{rid}"]').click()
            held=[];endpoint='**/api/batches/'+b['id']+'/regroup'
            page.route(endpoint,hold);page.locator('#review-split').click()
            page.wait_for_function('() => reviewSaving')
            page.keyboard.press('Escape');expect(page.locator('#review-dialog')).not_to_be_visible()
            other_id=other['candidates'][0]['id']
            page.locator(f'[data-review-open="{other_id}"]').click()
            expect(page.locator('#review-name')).to_be_enabled()
            page.locator('#review-name').fill('另一批次的新编辑')
            for _ in range(50):
                if held:break
                page.wait_for_timeout(20)
            assert held
            for route,response in held:route.fulfill(response=response)
            page.unroute(endpoint);page.wait_for_function('() => !reviewSaving')
            expect(page.locator('#review-dialog')).to_be_visible()
            expect(page.locator('#review-name')).to_have_value('另一批次的新编辑')
            page.locator('#review-close-footer').click();page.wait_for_function('() => !reviewDirty.size')
            assert client.get('/api/batches/'+other['id']).json['candidates'][0]['name']=='另一批次的新编辑'
            # A failed request releases the lock and keeps the pre-request draft.
            page.locator(f'[data-review-open="{rid}"]').click();page.locator('#review-name').fill('失败后继续填写')
            failed=[];page.route(endpoint,lambda route:failed.append(route))
            page.locator('#review-split').click()
            expect(page.locator('#review-name')).to_be_disabled()
            for _ in range(50):
                if failed:break
                page.wait_for_timeout(20)
            assert failed
            failed[0].fulfill(status=503,content_type='application/json',body='{"error":"temporary failure"}')
            page.unroute(endpoint);page.wait_for_function('() => !reviewSaving')
            expect(page.locator('#review-name')).to_be_enabled()
            expect(page.locator('#review-name')).to_have_value('失败后继续填写')
            page.locator('#review-name').fill('失败恢复后的编辑');page.locator('#review-close-footer').click()
            page.wait_for_function('() => !reviewDirty.size')
            assert next(r for r in client.get('/api/batches/'+b['id']).json['candidates'] if r['id']==rid)['name']=='失败恢复后的编辑'
            assert not errors,errors
            browser.close()
            print('PASS: split/merge/delete held response, Esc/reopen, read-only or retained edits, newer session stays open, post-response edits persist, other-batch editing and failure recovery')
    finally:server.shutdown()
