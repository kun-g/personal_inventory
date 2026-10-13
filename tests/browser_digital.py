"""Digital holdings page in a real browser: temporary data, placeholder numbers only.

Numbers are +86 100 0000 000N (100 is not a mobile prefix); names and amounts are invented.
Flow: totals on the home page → cancel a subscription → totals and risks update → quick create.
Also covers the inferred-date guard, number reveal, a charge, rebinding, a version conflict and
390px / 1365px layout. Issue #138: the charges ahead name holdings without a charge day and lead
to filling it in; quick create makes a phone line without its number, which is filled in later;
the inventory page shows an entry card (monthly total and risk count) in the first screen.
Screenshots go to artifacts/<branch>/.
"""
import json
import os
import re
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
    # No charge day: counted in the totals but never among the charges ahead (issue #138).
    dict(name='示例编程助手 Pro', group='ai', amount='100', cycle='monthly', used_by='personal', paid_by='personal'),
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


FULL = '+8610000000001'


def full_number_in_dom(page):
    # Attributes and text, not live input values: what stays in the page after hiding or closing.
    return FULL in page.evaluate('document.documentElement.innerHTML')


def no_horizontal_scroll(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), page.evaluate(
        'document.documentElement.scrollWidth')


def first_screen(page, selector):
    """Fully inside the viewport at the top of the page and above the fixed bottom navigation."""
    return page.evaluate('''selector => {
     window.scrollTo(0, 0);
     const box = document.querySelector(selector).getBoundingClientRect();
     const nav = document.querySelector('nav').getBoundingClientRect();
     return box.top >= 0 && box.bottom <= Math.min(innerHeight, nav.top) && box.height >= 44;
    }''', selector)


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

            # Entry from the inventory page: a summary card in the first screen; the bottom navigation keeps its four tabs.
            page.locator('nav [data-view=find]').click()
            entry = page.locator('#open-digital')
            expect(entry).to_contain_text('每月 ¥545.25')
            expect(entry).to_contain_text('3 条风险')
            expect(entry).to_contain_text('6 条在扣')
            assert first_screen(page, '#open-digital')
            no_horizontal_scroll(page)
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.wait_for_timeout(600)  # Let the smooth scroll from switching views settle before the shot.
            page.screenshot(path=str(SHOTS / 'inventory-entry-390.png'))
            page.set_viewport_size({'width': 1365, 'height': 900})
            assert first_screen(page, '#open-digital')
            page.screenshot(path=str(SHOTS / 'inventory-entry-1365.png'))
            page.set_viewport_size({'width': 390, 'height': 844})
            entry.click()
            expect(page.locator('#view-digital')).to_be_visible()
            assert page.locator('nav button').count() == 4
            totals = page.locator('#digital-totals')
            expect(totals).to_contain_text('¥545.25')   # 142 + 25 + 100 + 213 + 6.25 + 59
            expect(totals).to_contain_text('¥332.25')   # personal use
            expect(totals).to_contain_text('¥213.00')   # company use and awaiting reimbursement
            expect(totals).to_contain_text('44%')       # AI 242 / 545.25
            expect(totals).to_contain_text('粗算')
            upcoming, risks, groups = page.locator('#digital-upcoming'), page.locator('#digital-risks'), page.locator('#digital-groups')
            expect(upcoming).to_contain_text('示例视频会员')
            expect(upcoming.locator('[data-digital="%s"]' % ids['示例 AI 助手 Plus'])).to_contain_text('推算')
            undated = upcoming.locator('.digital-undated')
            expect(undated.locator('summary')).to_have_text('另有 1 条在扣的条目不知道扣费日，每月约 ¥100.00 没算进来')
            expect(upcoming.locator('[data-digital="%s"]' % ids['示例编程助手 Pro'])).to_have_count(0)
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
            screenshot(page, 'digital-home-390.png', 390)
            page.set_viewport_size({'width': 1365, 'height': 900})
            no_horizontal_scroll(page)
            assert not small_targets(page, '#view-digital'), small_targets(page, '#view-digital')
            screenshot(page, 'digital-home-1365.png', 1365)
            page.set_viewport_size({'width': 390, 'height': 844})

            # Issue #138: open the hint to see which holdings lack a charge day, then fill one in from there.
            pro = undated.locator('[data-digital-date="%s"]' % ids['示例编程助手 Pro'])
            expect(pro).to_be_hidden()
            undated.locator('summary').click()
            expect(pro).to_be_visible()
            expect(pro).to_contain_text('月付 · ¥100.00 / 月')
            expect(pro).to_contain_text('补扣费日')
            no_horizontal_scroll(page)
            assert not small_targets(page, '#digital-upcoming'), small_targets(page, '#digital-upcoming')
            undated.scroll_into_view_if_needed()
            page.screenshot(path=str(SHOTS / 'digital-undated-390.png'))
            pro.click()
            dialog, form = page.locator('#digital-dialog'), page.locator('#digital-edit-form')
            expect(page.locator('#digital-detail-title')).to_have_text('示例编程助手 Pro')
            expect(form.locator('[name=next_charge_on]')).to_be_focused()
            expect(form.locator('.digital-hint')).to_contain_text('还不知道扣费日')
            page.screenshot(path=str(SHOTS / 'digital-undated-detail-390.png'))
            form.locator('[name=next_charge_on]').fill(day(8))
            form.locator('#digital-save').click()
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            page.locator('#digital-detail-close').click()
            expect(upcoming.locator('[data-digital="%s"]' % ids['示例编程助手 Pro'])).to_contain_text('¥100.00')
            expect(upcoming.locator('.digital-undated')).to_have_count(0)
            assert client.get(f"/api/digital/holdings/{ids['示例编程助手 Pro']}").json['next_charge_on'] == day(8)

            # Cancel a subscription: only the status changes, with the last usable day.
            groups.locator('[data-digital="%s"]' % ids['示例视频会员']).click()
            expect(dialog).to_be_visible()
            page.locator('#digital-cancel-open').click()
            expect(page.locator('#digital-cancel-until')).to_have_value(day(10))
            page.locator('#digital-cancel-form button[type=submit]').click()
            expect(dialog.locator('.digital-detail-money')).to_contain_text('已取消')
            expect(dialog.locator('.digital-facts')).to_contain_text('能用到')
            no_horizontal_scroll(page)
            assert not small_targets(page, '#digital-dialog'), small_targets(page, '#digital-dialog')
            page.locator('#digital-detail-close').click()
            expect(totals).to_contain_text('¥520.25')
            expect(totals).to_contain_text('47%')       # AI 242 / 520.25
            expect(risks.locator('[data-risk=cancelled_ending]')).to_contain_text('示例视频会员')
            expect(upcoming).not_to_contain_text('示例视频会员')
            expect(groups.locator('[data-digital="%s"]' % ids['示例视频会员'])).to_contain_text('已取消')
            cancelled = client.get(f"/api/digital/holdings/{ids['示例视频会员']}").json
            assert (cancelled['status'], cancelled['ends_on'], cancelled['amount']) == ('cancelled', day(10), '25.00')

            # An inferred next charge is labelled and never written back by the edit form.
            groups.locator('[data-digital="%s"]' % ids['示例 AI 助手 Plus']).click()
            expect(dialog.locator('.digital-facts')).to_contain_text('推算')
            expect(form.locator('[name=next_charge_on]')).to_have_value('')
            expect(page.locator('#toast')).to_be_hidden(timeout=10000)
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

            # Masked by default; one tap reveals the number, another hides it and empties the number box.
            phone_id = ids['电信主力号']
            phone_row = groups.locator('[data-digital="%s"]' % phone_id)
            phone_row.click()
            number, number_input = page.locator('#digital-number'), form.locator('[name=number]')
            expect(number).to_have_text('••••••••••0001')
            assert not full_number_in_dom(page)
            page.locator('#digital-reveal').click()
            expect(number).to_have_text(FULL)
            expect(number_input).to_have_value(FULL)
            assert number_input.get_attribute('value') is None
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            page.locator('#digital-reveal').click()
            expect(number).to_have_text('••••••••••0001')
            expect(number_input).to_have_value('')
            assert not full_number_in_dom(page)
            # A new number typed while revealed is emptied too when hiding, with a notice.
            page.locator('#digital-reveal').click()
            expect(number).to_have_text(FULL)
            number_input.fill('+86 100 0000 0004')
            page.locator('#digital-reveal').click()
            expect(number_input).to_have_value('')
            expect(page.locator('#digital-detail-status')).to_contain_text('没保存的新号码也清空了')
            # Phone-only statuses follow the kind select.
            assert form.locator('[name=status] option[value=reclaimed]').count() == 1
            form.locator('[name=kind]').select_option('subscription')
            assert form.locator('[name=status] option[value=reclaimed]').count() == 0
            form.locator('[name=kind]').select_option('phone')
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            # Reveal, then close with the button or Esc: the full number does not stay in the closed sheet.
            page.locator('#digital-reveal').click()
            expect(number).to_have_text(FULL)
            page.locator('#digital-detail-close').click()
            expect(dialog).to_be_hidden()
            assert not full_number_in_dom(page)
            phone_row.click()
            page.locator('#digital-reveal').click()
            expect(number).to_have_text(FULL)
            page.keyboard.press('Escape')
            expect(dialog).to_be_hidden()
            expect(page.locator('#digital-detail-top')).to_be_empty()
            assert not full_number_in_dom(page)

            # Reveal, reload after a conflict, then hide: the re-rendered form keeps no full number either.
            phone_row.click()
            page.locator('#digital-reveal').click()
            expect(number).to_have_text(FULL)
            form.locator('[name=carrier]').fill('联通')
            current = client.get(f'/api/digital/holdings/{phone_id}').json
            response = client.put(f'/api/digital/holdings/{phone_id}', headers=H, json=dict(
                operation_id=uid(), version=current['version'], reason='另一处修改', changes={'notes': '别处改的号码备注'}))
            assert response.status_code == 200, response.json
            form.locator('#digital-save').click()
            expect(page.locator('#digital-conflict')).to_be_visible()
            page.locator('#digital-rebase').click()
            expect(page.locator('#digital-conflict')).to_be_hidden()  # the reload has re-rendered the form
            expect(form.locator('[name=carrier]')).to_have_value('联通')
            expect(number_input).to_have_value(FULL)
            expect(page.locator('#digital-edit-status')).to_have_text('改了 1 项，未保存')
            page.locator('#digital-reveal').click()
            expect(number).to_have_text('••••••••••0001')
            assert not full_number_in_dom(page)
            form.locator('#digital-save').click()
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            stored = client.get(f'/api/digital/holdings/{phone_id}').json
            assert (stored['phone']['carrier'], stored['notes']) == ('联通', '别处改的号码备注'), stored

            # Record a charge; the date field fits in the sheet at 390px.
            page.locator('#digital-charge-open').click()
            expect(page.locator('#digital-charge-amount')).to_have_value('59.00')
            assert dialog.evaluate('d => d.scrollWidth <= d.clientWidth'), dialog.evaluate('d => [d.scrollWidth, d.clientWidth]')
            no_horizontal_scroll(page)
            page.locator('#digital-charge-form button[type=submit]').click()
            charges = dialog.locator('.digital-charges')
            expect(charges).to_contain_text('扣费记录（1）')
            expect(charges).to_contain_text(TODAY.isoformat())
            expect(charges).to_contain_text('¥59.00')
            page.locator('#digital-detail-close').click()

            # Repeated taps on the same holding: a tap while a reveal is on its way hides and cancels it,
            # and no answer may bring the full number back after the last hide, whatever order they arrive in.
            reveals = lambda url: url.endswith(f'/api/digital/holdings/{phone_id}?reveal=1')
            held = []
            page.route(reveals, lambda route: held.append(route))

            def wait_held(count):
                for _ in range(50):
                    if len(held) >= count:
                        return
                    page.wait_for_timeout(100)
                raise AssertionError(f'expected {count} held reveal requests, got {len(held)}')

            def release(route):
                with page.expect_response(lambda response: reveals(response.url)):
                    route.continue_()
                page.wait_for_timeout(300)

            phone_row.click()
            reveal = page.locator('#digital-reveal')
            reveal.click()                      # first reveal, held
            wait_held(1)
            expect(reveal).to_have_text('隐藏号码')
            expect(number).to_have_text('••••••••••0001')
            reveal.click()                      # hide before it returns
            expect(reveal).to_have_text('显示号码')
            release(held[0])
            expect(number).to_have_text('••••••••••0001')
            expect(number_input).to_have_value('')
            assert not full_number_in_dom(page)
            reveal.click()                      # second reveal, held
            wait_held(2)
            reveal.click()                      # hide
            reveal.click()                      # third reveal, held
            wait_held(3)
            release(held[2])                    # the newest answer shows the number
            expect(number).to_have_text(FULL)
            reveal.click()                      # hide again
            expect(number).to_have_text('••••••••••0001')
            release(held[1])                    # an older answer arriving last is dropped
            expect(number).to_have_text('••••••••••0001')
            expect(reveal).to_have_text('显示号码')
            expect(number_input).to_have_value('')
            assert not full_number_in_dom(page)
            page.unroute(reveals)
            page.locator('#digital-detail-close').click()

            # A reveal answer that arrives after switching to another holding is dropped.
            held = []
            late = lambda url: url.endswith(f'/api/digital/holdings/{phone_id}?reveal=1')
            page.route(late, lambda route: held.append(route))
            phone_row.click()
            page.locator('#digital-reveal').click()
            for _ in range(50):
                if held:
                    break
                page.wait_for_timeout(100)
            assert held, 'reveal request was not intercepted'
            page.locator('#digital-detail-close').click()
            risks.locator('[data-digital="%s"]' % ids['已回收号码']).click()
            expect(page.locator('#digital-detail-title')).to_have_text('已回收号码')
            with page.expect_response(lambda response: late(response.url)):
                held[0].continue_()
            page.wait_for_timeout(300)
            expect(number).to_have_text('••••••••••0005')
            assert not full_number_in_dom(page)
            page.unroute(late)

            # Tick off rebound accounts on the reclaimed number; once all are done the reminder ends.
            expect(page.locator('.digital-rebind')).to_contain_text('支付宝')
            assert not small_targets(page, '#digital-dialog'), small_targets(page, '#digital-dialog')
            page.locator('.digital-check', has_text='支付宝').click()
            page.locator('#digital-rebind-save').click()
            expect(page.locator('.digital-rebind')).not_to_contain_text('支付宝')
            stored = client.get(f"/api/digital/holdings/{ids['已回收号码']}").json
            assert stored['phone']['bound_accounts'] == ['示例银行 App', '示例游戏账号'], stored['phone']
            expect(risks).to_contain_text('待换绑：示例银行 App、示例游戏账号')
            page.locator('.digital-check', has_text='示例银行 App').click()
            page.locator('.digital-check', has_text='示例游戏账号').click()
            page.locator('#digital-rebind-save').click()
            expect(page.locator('.digital-rebind')).to_contain_text('都已换绑')
            assert client.get(f"/api/digital/holdings/{ids['已回收号码']}").json['phone']['bound_accounts'] == []
            page.locator('#digital-detail-close').click()
            expect(risks.locator('[data-risk=phone_rebind]')).to_have_count(0)
            expect(risks).not_to_contain_text('已回收号码')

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
            expect(page.locator('#digital-conflict')).to_be_hidden()  # the reload has re-rendered the form
            # Only the typed change is carried over; the other writer's note is not reverted.
            expect(form.locator('[name=notes]')).to_have_value('别处改的备注')
            expect(form.locator('[name=channel]')).to_have_value('卡尾号 1111')
            expect(page.locator('#digital-edit-status')).to_have_text('改了 1 项，未保存')
            form.locator('#digital-save').click()
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            stored = client.get(f'/api/digital/holdings/{design}').json
            assert (stored['channel'], stored['notes']) == ('卡尾号 1111', '别处改的备注'), stored
            page.locator('#digital-detail-close').click()

            # After a conflict, a kind changed to phone keeps its phone-only status.
            server_id = ids['示例云服务器']
            groups.locator('[data-digital="%s"]' % server_id).click()
            form.locator('[name=kind]').select_option('phone')
            form.locator('[name=number]').fill('+86 100 0000 0003')
            form.locator('[name=status]').select_option('reclaimed')
            current = client.get(f'/api/digital/holdings/{server_id}').json
            response = client.put(f'/api/digital/holdings/{server_id}', headers=H, json=dict(
                operation_id=uid(), version=current['version'], reason='另一处修改', changes={'notes': '别处改的服务器备注'}))
            assert response.status_code == 200, response.json
            form.locator('#digital-save').click()
            expect(page.locator('#digital-conflict')).to_be_visible()
            page.locator('#digital-rebase').click()
            expect(page.locator('#digital-conflict')).to_be_hidden()  # the reload has re-rendered the form
            expect(form.locator('[name=kind]')).to_have_value('phone')
            expect(form.locator('[name=status]')).to_have_value('reclaimed')
            expect(form.locator('[name=number]')).to_have_value('+86 100 0000 0003')
            expect(form.locator('[name=notes]')).to_have_value('别处改的服务器备注')
            form.locator('#digital-save').click()
            expect(page.locator('#digital-edit-status')).to_have_text('没有改动')
            stored = client.get(f'/api/digital/holdings/{server_id}').json
            assert (stored['kind'], stored['status'], stored['notes'], stored['phone']['number_tail']) == (
                'phone', 'reclaimed', '别处改的服务器备注', '0003'), stored
            page.locator('#digital-detail-close').click()
            # Reclaimed with no bound accounts: no rebinding reminder.
            expect(risks.locator('[data-risk=charge_failed]')).to_have_count(0)
            expect(risks.locator('[data-risk=phone_rebind]')).to_have_count(0)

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
            expect(totals).to_contain_text('¥532.25')
            expect(groups).to_contain_text('示例笔记应用')
            expect(upcoming).to_contain_text('示例笔记应用')
            created = [h for h in client.get('/api/digital/holdings').json['holdings'] if h['name'] == '示例笔记应用']
            assert len(created) == 1 and created[0]['next_charge_on'] == day(5) and created[0]['amount'] == '12.00'

            # Issue #138: quick create a phone line straight away, leaving out its number, amount and cycle.
            page.locator('#digital-new').click()
            expect(page.locator('#digital-new-title')).to_have_text('新建订阅')
            expect(page.locator('#digital-new-phone')).to_be_hidden()
            new_cycle = page.locator('#digital-new-cycle')
            page.locator('#digital-new-kind').select_option('phone')
            expect(page.locator('#digital-new-title')).to_have_text('新建号码')
            expect(page.locator('#digital-new-phone')).to_be_visible()
            expect(new_cycle).to_have_value('')
            expect(new_cycle).to_have_text(re.compile('不填（按月记）'))
            expect(page.locator('#digital-new-form [data-new-optional]').first).to_be_visible()
            # A typed number does not stay behind when the sheet is closed.
            page.locator('#digital-new-number').fill('+86 100 0000 0006')
            page.locator('#digital-new-close').click()
            page.locator('#digital-new').click()
            expect(page.locator('#digital-new-number')).to_have_value('')
            expect(page.locator('#digital-new-title')).to_have_text('新建号码')
            # A cycle picked before switching kinds is kept, and a phone line may still leave it out.
            page.locator('#digital-new-kind').select_option('subscription')
            new_cycle.select_option('yearly')
            page.locator('#digital-new-kind').select_option('phone')
            expect(new_cycle).to_have_value('yearly')
            new_cycle.select_option('')
            page.locator('#digital-new-name').fill('示例备用线路')
            page.locator('#digital-new-carrier').fill('移动')
            page.locator('#digital-new-payment').select_option('manual')
            page.locator('#digital-new-topup').fill(day(-3))
            assert page.locator('#digital-new-dialog').evaluate('d => d.scrollWidth <= d.clientWidth')
            no_horizontal_scroll(page)
            assert not small_targets(page, '#digital-new-dialog'), small_targets(page, '#digital-new-dialog')
            page.screenshot(path=str(SHOTS / 'digital-new-phone-390.png'))
            page.locator('#digital-new-form button[type=submit]').click()
            expect(page.locator('#digital-new-dialog')).to_be_hidden()
            line = next(h for h in client.get('/api/digital/holdings', query_string={'reveal': '1'}).json['holdings']
                        if h['name'] == '示例备用线路')
            assert (line['kind'], line['cycle'], line['amount']) == ('phone', 'monthly', None), line
            assert line['phone'] == {'number': None, 'number_masked': False, 'number_tail': None, 'carrier': '移动',
                                     'purpose': '', 'payment': 'manual', 'last_topup_on': day(-3),
                                     'bound_accounts': []}, line['phone']
            posted = json.loads([body for method, url, body in writes if method == 'POST' and url.endswith('/api/digital/holdings')][-1])
            assert posted['cycle'] == 'monthly' and 'number' not in posted['phone'], posted
            missing = risks.locator('[data-risk=phone_number_missing]')
            expect(missing).to_have_count(1)
            expect(missing).to_contain_text('号码待补')
            expect(missing).to_contain_text('示例备用线路')
            expect(groups.locator('[data-digital="%s"]' % line['id'])).to_contain_text('号码待补')
            expect(upcoming.locator('.digital-undated')).to_have_count(0)  # Manual top-up: followed in risks.
            expect(totals).to_contain_text('¥532.25')
            no_horizontal_scroll(page)
            screenshot(page, 'digital-home-after-390.png', 390)
            # The number is filled in later from the detail; the reminder then ends.
            missing.click()
            expect(dialog.locator('.digital-phone-missing')).to_contain_text('号码待补')
            expect(page.locator('#digital-reveal')).to_have_count(0)
            form.locator('[name=number]').fill('+86 100 0000 0006')
            form.locator('#digital-save').click()
            expect(page.locator('#digital-number')).to_have_text('••••••••••0006')
            page.locator('#digital-detail-close').click()
            expect(risks.locator('[data-risk=phone_number_missing]')).to_have_count(0)
            expect(groups.locator('[data-digital="%s"]' % line['id'])).to_contain_text('尾号 0006')
            # The sheet starts over as a monthly subscription after a save, whatever cycle was picked before.
            page.locator('#digital-new').click()
            expect(page.locator('#digital-new-title')).to_have_text('新建订阅')
            expect(page.locator('#digital-new-phone')).to_be_hidden()
            expect(new_cycle).to_have_value('monthly')
            page.locator('#digital-new-close').click()

            # Back on the inventory page, the entry card shows the totals and risks after these changes.
            page.locator('#close-digital').click()
            expect(page.locator('#view-find')).to_be_visible()
            risk_count = len(client.get('/api/digital/risks').json['items'])
            expect(entry).to_contain_text('每月 ¥532.25')
            expect(entry).to_contain_text(f'{risk_count} 条风险')
            assert first_screen(page, '#open-digital')

            no_horizontal_scroll(page)
            assert not errors, errors
            browser.close()
            print('PASS: inventory entry card in the first screen → digital home totals → undated hint → fill a charge day → cancel → totals and risks update → '
                  'quick create; phone line without a number → fill it later; inferred guard, reveal, charge, rebind, '
                  'conflict, 390/1365 layout; screenshots in', SHOTS)
    finally:
        server.shutdown()
