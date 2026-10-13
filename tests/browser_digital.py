"""Digital holdings page in a real browser: temporary data, placeholder numbers only.

Numbers are +86 100 0000 000N (100 is not a mobile prefix); names and amounts are invented.
Flow: totals on the home page → cancel a subscription → totals and risks update → quick create.
Also covers the inferred-date guard, number reveal, a charge, rebinding, a version conflict and
390px / 1365px layout. Screenshots go to artifacts/<branch>/.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from datetime import date, timedelta

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from app import create_app
from test_app import H, uid

CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
ROOT = Path(__file__).resolve().parents[1]
BRANCH = subprocess.run(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
SHOTS = ROOT / 'artifacts' / (BRANCH if BRANCH and BRANCH != 'HEAD' else 'digital-web')
TODAY = date.today()


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


SEED = [
    dict(name='示例 AI 助手 Plus', group='ai', amount='20', currency='USD', cycle='monthly', last_charged_on=day(-12),
         channel='卡尾号 0000', used_by='personal', paid_by='personal'),
    dict(name='示例视频会员', group='media_reading', amount='25', cycle='monthly', next_charge_on=day(10),
         used_by='personal', paid_by='personal'),
    dict(name='示例设计工具团队版', group='design', amount='30', currency='USD', cycle='monthly', quantity=2,
         last_charged_on=day(-20), used_by='company', paid_by='personal'),
    dict(name='example-domain.test', kind='domain', group='dev_cloud', amount='150', cycle='multi_year', cycle_years=2,
         next_charge_on=day(17), paid_by='personal'),
    dict(name='示例云服务器', kind='server', group='dev_cloud', amount='60', cycle='monthly', status='failed',
         paid_by='personal'),
    dict(name='电信主力号', kind='phone', amount='59', cycle='monthly', last_charged_on=day(-5), paid_by='personal',
         phone=dict(number='+86 100 0000 0001', carrier='电信', purpose='主力号')),
    dict(name='已回收号码', kind='phone', cycle='monthly', status='reclaimed', paid_by='personal',
         phone=dict(number='+86 100 0000 0005', carrier='电信', payment='manual',
                    bound_accounts=['示例银行 App', '支付宝', '示例游戏账号'])),
]
TAP_TARGETS = '''root => [...root.querySelectorAll('button, select, input:not([type=checkbox]):not([type=hidden]), summary, label.digital-check')]
 .filter(el => el.offsetParent !== null && !el.closest('.hidden'))
 .map(el => { const r = el.getBoundingClientRect(); return {text: (el.textContent || el.name || el.id).trim().slice(0, 30), w: r.width, h: r.height}; })
 .filter(box => box.w < 44 || box.h < 44)'''


def no_horizontal_scroll(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), page.evaluate(
        'document.documentElement.scrollWidth')


def small_targets(page, selector):
    return page.locator(selector).evaluate(TAP_TARGETS)


def screenshot(page, name, width):
    # A viewport as tall as the page keeps the fixed bottom navigation at the bottom of the image.
    page.set_viewport_size({'width': width, 'height': 844})
    height = page.evaluate('document.documentElement.scrollHeight')
    page.set_viewport_size({'width': width, 'height': height})
    page.screenshot(path=str(SHOTS / name))
    page.set_viewport_size({'width': width, 'height': 844})


with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp) / 'data', password='browser-test', testing=True)
    client = app.test_client()
    client.post('/api/login', headers=H, json={'password': 'browser-test'})
    ids = {}
    for sample in SEED:
        response = client.post('/api/digital/holdings', headers=H, json=dict(operation_id=uid(), **sample))
        assert response.status_code == 201, response.json
        ids[sample['name']] = response.json['id']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
            errors, writes = [], []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('request', lambda request: writes.append((request.method, request.url, request.post_data))
                    if '/api/digital/' in request.url and request.method != 'GET' else None)
            page.goto(f'http://127.0.0.1:{server.server_port}')
            page.locator('#password').fill('browser-test')
            page.locator('#login-form button').click()
            expect(page.locator('#view-batch')).to_be_visible()

            # Entry from the inventory page; the bottom navigation keeps its four tabs.
            page.locator('nav [data-view=find]').click()
            page.locator('#open-digital').click()
            expect(page.locator('#view-digital')).to_be_visible()
            assert page.locator('nav button').count() == 4
            totals = page.locator('#digital-totals')
            expect(totals).to_contain_text('¥445.25')   # 142 + 25 + 213 + 6.25 + 59
            expect(totals).to_contain_text('¥232.25')   # personal use
            expect(totals).to_contain_text('¥213.00')   # company use and awaiting reimbursement
            expect(totals).to_contain_text('32%')       # AI 142 / 445.25
            expect(totals).to_contain_text('粗算')
            upcoming, risks, groups = page.locator('#digital-upcoming'), page.locator('#digital-risks'), page.locator('#digital-groups')
            expect(upcoming).to_contain_text('示例视频会员')
            expect(upcoming.locator('[data-digital="%s"]' % ids['示例 AI 助手 Plus'])).to_contain_text('推算')
            expect(risks).to_contain_text('example-domain.test')
            expect(risks).to_contain_text('示例云服务器')
            expect(risks).to_contain_text('待换绑：示例银行 App、支付宝、示例游戏账号')
            expect(risks.locator('[data-risk]')).to_have_count(3)
            for name in ids:
                expect(groups).to_contain_text(name)
            expect(groups.locator('[data-digital="%s"]' % ids['示例视频会员'])).to_contain_text('在扣')
            assert '+8610000000001' not in page.locator('#view-digital').inner_text()
            no_horizontal_scroll(page)
            assert not small_targets(page, '#view-digital'), small_targets(page, '#view-digital')
            SHOTS.mkdir(parents=True, exist_ok=True)
            screenshot(page, 'digital-home-390.png', 390)
            page.set_viewport_size({'width': 1365, 'height': 900})
            no_horizontal_scroll(page)
            assert not small_targets(page, '#view-digital'), small_targets(page, '#view-digital')
            screenshot(page, 'digital-home-1365.png', 1365)
            page.set_viewport_size({'width': 390, 'height': 844})

            # Cancel a subscription: only the status changes, with the last usable day.
            groups.locator('[data-digital="%s"]' % ids['示例视频会员']).click()
            dialog = page.locator('#digital-dialog')
            expect(dialog).to_be_visible()
            page.locator('#digital-cancel-open').click()
            expect(page.locator('#digital-cancel-until')).to_have_value(day(10))
            page.locator('#digital-cancel-form button[type=submit]').click()
            expect(dialog.locator('.digital-detail-money')).to_contain_text('已取消')
            expect(dialog.locator('.digital-facts')).to_contain_text('能用到')
            no_horizontal_scroll(page)
            assert not small_targets(page, '#digital-dialog'), small_targets(page, '#digital-dialog')
            page.locator('#digital-detail-close').click()
            expect(totals).to_contain_text('¥420.25')
            expect(totals).to_contain_text('34%')       # AI 142 / 420.25
            expect(risks.locator('[data-risk=cancelled_ending]')).to_contain_text('示例视频会员')
            expect(upcoming).not_to_contain_text('示例视频会员')
            expect(groups.locator('[data-digital="%s"]' % ids['示例视频会员'])).to_contain_text('已取消')
            cancelled = client.get(f"/api/digital/holdings/{ids['示例视频会员']}").json
            assert (cancelled['status'], cancelled['ends_on'], cancelled['amount']) == ('cancelled', day(10), '25.00')

            # An inferred next charge is labelled and never written back by the edit form.
            groups.locator('[data-digital="%s"]' % ids['示例 AI 助手 Plus']).click()
            expect(dialog.locator('.digital-facts')).to_contain_text('推算')
            form = page.locator('#digital-edit-form')
            expect(form.locator('[name=next_charge_on]')).to_have_value('')
            page.screenshot(path=str(SHOTS / 'digital-detail-390.png'))
            form.locator('[name=notes]').fill('网页测试备注')
            expect(page.locator('#digital-edit-status')).to_have_text('改了 1 项，未保存')
            form.locator('#digital-save').click()
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            put = [json.loads(body) for method, url, body in writes if method == 'PUT' and ids['示例 AI 助手 Plus'] in url]
            assert put and put[-1]['changes'] == {'notes': '网页测试备注'}, put
            stored = client.get(f"/api/digital/holdings/{ids['示例 AI 助手 Plus']}").json
            assert stored['next_charge_on'] is None and stored['next_charge_is_inferred'] is True, stored
            assert stored['notes'] == '网页测试备注', stored
            page.locator('#digital-detail-close').click()

            # Masked by default; one tap reveals the number, another hides it again.
            groups.locator('[data-digital="%s"]' % ids['电信主力号']).click()
            number = page.locator('#digital-number')
            expect(number).to_have_text('••••••••••0001')
            page.locator('#digital-reveal').click()
            expect(number).to_have_text('+8610000000001')
            expect(form.locator('[name=number]')).to_have_value('+8610000000001')
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            page.locator('#digital-reveal').click()
            expect(number).to_have_text('••••••••••0001')
            expect(form.locator('[name=number]')).to_have_value('')
            # Phone-only statuses follow the kind select.
            assert form.locator('[name=status] option[value=reclaimed]').count() == 1
            form.locator('[name=kind]').select_option('subscription')
            assert form.locator('[name=status] option[value=reclaimed]').count() == 0
            form.locator('[name=kind]').select_option('phone')
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')

            # Record a charge.
            page.locator('#digital-charge-open').click()
            expect(page.locator('#digital-charge-amount')).to_have_value('59.00')
            page.locator('#digital-charge-form button[type=submit]').click()
            charges = dialog.locator('.digital-charges')
            expect(charges).to_contain_text('扣费记录（1）')
            expect(charges).to_contain_text(TODAY.isoformat())
            expect(charges).to_contain_text('¥59.00')
            page.locator('#digital-detail-close').click()

            # Tick off one rebound account on the reclaimed number.
            risks.locator('[data-digital="%s"]' % ids['已回收号码']).click()
            expect(page.locator('.digital-rebind')).to_contain_text('支付宝')
            assert not small_targets(page, '#digital-dialog'), small_targets(page, '#digital-dialog')
            page.locator('.digital-check', has_text='支付宝').click()
            page.locator('#digital-rebind-save').click()
            expect(page.locator('.digital-rebind')).not_to_contain_text('支付宝')
            stored = client.get(f"/api/digital/holdings/{ids['已回收号码']}").json
            assert stored['phone']['bound_accounts'] == ['示例银行 App', '示例游戏账号'], stored['phone']
            page.locator('#digital-detail-close').click()
            expect(risks).to_contain_text('待换绑：示例银行 App、示例游戏账号')

            # A version conflict keeps the typed change; reloading the latest version then saves it.
            design = ids['示例设计工具团队版']
            groups.locator('[data-digital="%s"]' % design).click()
            form.locator('[name=channel]').fill('卡尾号 1111')
            current = client.get(f'/api/digital/holdings/{design}').json
            response = client.put(f'/api/digital/holdings/{design}', headers=H, json=dict(
                operation_id=uid(), version=current['version'], reason='另一处修改', changes={'notes': '别处改的备注'}))
            assert response.status_code == 200, response.json
            form.locator('#digital-save').click()
            expect(page.locator('#digital-conflict')).to_be_visible()
            expect(form.locator('[name=channel]')).to_have_value('卡尾号 1111')
            page.locator('#digital-rebase').click()
            # Only the typed change is carried over; the other writer's note is not reverted.
            expect(form.locator('[name=notes]')).to_have_value('别处改的备注')
            expect(form.locator('[name=channel]')).to_have_value('卡尾号 1111')
            expect(page.locator('#digital-edit-status')).to_have_text('改了 1 项，未保存')
            form.locator('#digital-save').click()
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            stored = client.get(f'/api/digital/holdings/{design}').json
            assert (stored['channel'], stored['notes']) == ('卡尾号 1111', '别处改的备注'), stored
            page.locator('#digital-detail-close').click()

            # Quick create needs only name, amount, currency, cycle and next charge date.
            page.locator('#digital-new').click()
            expect(page.locator('#digital-new-dialog')).to_be_visible()
            assert not small_targets(page, '#digital-new-dialog'), small_targets(page, '#digital-new-dialog')
            page.locator('#digital-new-name').fill('示例笔记应用')
            page.locator('#digital-new-amount').fill('12')
            expect(page.locator('#digital-new-currency')).to_have_value('CNY')
            page.locator('#digital-new-cycle').select_option('monthly')
            page.locator('#digital-new-next').fill(day(5))
            page.locator('#digital-new-form button[type=submit]').click()
            expect(page.locator('#digital-new-dialog')).to_be_hidden()
            expect(totals).to_contain_text('¥432.25')
            expect(groups).to_contain_text('示例笔记应用')
            expect(upcoming).to_contain_text('示例笔记应用')
            created = [h for h in client.get('/api/digital/holdings').json['holdings'] if h['name'] == '示例笔记应用']
            assert len(created) == 1 and created[0]['next_charge_on'] == day(5) and created[0]['amount'] == '12.00'

            no_horizontal_scroll(page)
            assert not errors, errors
            browser.close()
            print('PASS: digital home totals → cancel → totals and risks update → quick create; '
                  'inferred guard, reveal, charge, rebind, conflict, 390/1365 layout; screenshots in', SHOTS)
    finally:
        server.shutdown()
