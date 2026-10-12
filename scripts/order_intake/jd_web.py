"""Read JD's rendered web pages through Orca; never access cookies or private APIs.

Every input is a page observed in the embedded browser. Captures remain private
local evidence, and this module does not connect to the inventory service.
"""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time
from decimal import Decimal
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

from .purchases import money


class CapturePaused(RuntimeError):
    pass


class CollectorBusy(RuntimeError):
    pass


@contextmanager
def collector_lock(out):
    """Only one collector may navigate JD for a capture directory at a time."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(out / 'collector.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise CollectorBusy('Another JD collector is already running') from error
        yield
    finally:
        os.close(descriptor)


class CapturePacer:
    """Adapt spacing to measured page work; keep one durable next-visit time."""
    def __init__(self, out, stage, interval=18, max_interval=90,
                 clock=None, sleep=None, progress=None):
        if interval <= 0 or max_interval < interval:
            raise ValueError('Invalid capture pacing policy')
        self.out, self.stage = Path(out), stage
        self.interval, self.max_interval = interval, max_interval
        self.clock, self.sleep = clock or time.time, sleep or time.sleep
        self.progress = progress
        self.visit_started = None

    def spacing(self, load):
        return min(self.max_interval, self.interval + 1.5 * (load or 0))

    def before_visit(self):
        path = self.out / 'pace.json'
        state = json.loads(path.read_text()) if path.exists() else {}
        while True:
            if (self.out / 'STOP').exists():
                raise CapturePaused('STOP file present')
            if self.progress:
                self.progress()
            due = max(state.get('next_visit_at', 0),
                      state.get('last_visit_at', -self.interval) + self.interval)
            remaining = due - self.clock()
            if remaining <= 0:
                break
            self.sleep(min(5, remaining))
        now = self.clock()
        load = state.get('smoothed_load_seconds') if state.get('stage') == self.stage else None
        self.visit_started = now
        write_private(path, {'stage':self.stage, 'last_visit_at':now,
            'next_visit_at':now + self.spacing(load), 'smoothed_load_seconds':load,
            'total_visits':state.get('total_visits', 0) + 1,
            'policy':{'mode':'adaptive','base_interval':self.interval,'max_interval':self.max_interval}})

    def finish_visit(self):
        if self.visit_started is None:
            return
        path = self.out / 'pace.json'
        state = json.loads(path.read_text())
        now = self.clock()
        elapsed = max(0, now - self.visit_started)
        previous = state.get('smoothed_load_seconds')
        load = elapsed if previous is None else .7 * previous + .3 * elapsed
        state.update(last_load_seconds=elapsed, smoothed_load_seconds=load,
                     next_visit_at=max(state['next_visit_at'],
                                       self.visit_started + self.spacing(load), now + 5))
        write_private(path, state)
        self.visit_started = None


def write_private(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + '.tmp')
    with open(tmp, 'w', encoding='utf-8', opener=lambda p, f: os.open(p, f, 0o600)) as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write('\n')
    tmp.replace(path)


def record_pause(out, page, stage, reason):
    """Keep the first cause when sibling collectors observe the shared stop."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        descriptor = os.open(out / 'STOP', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return
    with os.fdopen(descriptor, 'w') as handle:
        handle.write(reason + '\n')
    write_private(out / 'pause.json', {'reason': reason, 'page': page, 'stage': stage})


class Orca:
    def __init__(self, page, command='orca', pacer=None):
        self.page = page
        self.command = command
        self.pacer = pacer

    def before_navigation(self):
        if self.pacer:
            self.pacer.before_visit()

    def after_navigation(self):
        if self.pacer:
            self.pacer.finish_visit()

    def call(self, *args, page=True):
        if args and args[0] == 'goto':
            self.before_navigation()
        command = [self.command, *args]
        if page:
            command += ['--page', self.page]
        command += ['--json']
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as error:
            raise CapturePaused('Orca command timed out; inspect browser before resuming') from error
        try:
            response = json.loads(result.stdout)
        except ValueError as exc:
            raise CapturePaused('Orca returned invalid output; inspect locally') from exc
        if result.returncode or not response.get('ok'):
            raise CapturePaused(str(response.get('error', 'Orca command failed')))
        return response['result']

    def evaluate(self, expression):
        result = self.call('eval', '--expression', expression)['result']
        try:
            return json.loads(result)
        except (ValueError, TypeError):
            return result

    def snapshot(self):
        result = self.call('snapshot')
        check_page(result['origin'], result['snapshot'])
        return result


def check_page(url, text):
    host = urlparse(url).hostname or ''
    if (host.startswith('passport.') or '/risk_handler/' in urlparse(url).path
            or re.search(r'京东APP扫码登录|拖动滑块|安全验证|请完成验证|访问过于频繁|验证一下，购物无忧|快速验证', text)):
        raise CapturePaused('Login, verification, or rate-limit page; user action required')
    if not (host.endswith('.jd.com') or host.endswith('.jd.hk') or host in ('jd.com', 'jd.hk')):
        raise CapturePaused('Unexpected destination')


# Selectors below were inspected on the rendered 2026 order-list page.
LIST_EXPRESSION = r'''(() => {
 const text = (e, s) => e.querySelector(s)?.innerText.trim() || null;
 const cards = [...document.querySelectorAll('.orderCard-b731ca')];
 return {url: location.href, text: document.body.innerText,
   period:text(document,'.select-473145'), page:text(document,'.activePage-94ff0d'),
   next_enabled:!!document.querySelector('.nextBtn-06264f') && !document.querySelector('.nextBtn-06264f').disabled,
   cards: cards.map(e => ({
     order_number: text(e,'.orderMetas-4f212f')?.match(/\d{8,}/)?.[0],
     placed_at: text(e,'.orderTime-4e55a3'), merchant_label: text(e,'.shopNames-53c072'),
     status: text(e,'.statusText-ca72c5'), page_total: text(e,'.priceRow-56eb40'),
     payment_label: text(e,'.paymentTypeName-4077b2'),
     products: [...e.querySelectorAll('.productItem-f5a70e')].map(p=>({
       title:text(p,'h3'), quantity:text(p,'.countNum-d453df'),
       product_url:p.querySelector('.goodImg-5d650c')?.href,
       image_url:p.querySelector('.goodImg-5d650c img')?.src,
     })), has_detail:!!e.querySelector('.detailLink-7cef03')
   })), split_banners:[...document.querySelectorAll('.splitBanner-3d0a26')].map(e=>e.innerText)
 };
})()'''


# Only rendered table rows are items: hidden insurance template rows must not
# become fictitious purchases. No script elements or application state are read.
DETAIL_EXPRESSION = r'''(() => {
 const visible=e=>!!e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
 const t = document.body.innerText;
 const table=[...document.querySelectorAll('table')].find(e=>e.innerText.includes('商品编号'));
 const first=[...document.querySelectorAll('li')].find(e=>visible(e)&&e.innerText.trim().startsWith('商品总价'));
 const head=[...document.querySelectorAll('h4')].find(e=>e.innerText.trim()==='付款信息');
 return {url:location.href,text:t,
   status:document.querySelector('.state-lcol h3')?.innerText,
   payment_info:head?.parentElement.parentElement.innerText,
   payment_rows:first?[...first.parentElement.children].filter(visible).map(e=>({
     label:e.querySelector('.label')?.innerText.trim(), value:e.querySelector('.txt')?.innerText.trim(), raw:e.innerText
   })):[],
   table_headers:table?[...table.querySelectorAll('tr')][0].innerText.split('\t').map(s=>s.trim()):[],
   products:table?[...table.querySelectorAll('tbody tr')].filter(e=>visible(e)&&e.querySelector('td')).map(e=>({
     cells:[...e.querySelectorAll('td')].map(c=>c.innerText.trim()),
     sku:e.getAttribute('productid'),title:e.querySelector('.p-name')?.innerText.trim(),
     variant:e.querySelector('.p-extra')?.innerText.trim(),
     quantity:e.querySelector('.p-num')?.innerText.trim(),
     product_url:e.querySelector('.p-name a')?.href,image_url:e.querySelector('.p-img img')?.src,
   })):[],
   links:[...document.querySelectorAll('a')].filter(visible).filter(e=>/赠|订单|店铺|旗舰店/.test(e.innerText)).map(e=>({text:e.innerText,url:e.href}))
 };
})()'''


def capture(browser, out, name, kind):
    if (Path(out) / 'STOP').exists():
        raise CapturePaused('STOP file present')
    snapshot = browser.snapshot()
    data = browser.evaluate(LIST_EXPRESSION if kind == 'list' else DETAIL_EXPRESSION)
    check_page(data['url'], data['text'])
    data['captured_at'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    write_private(Path(out) / f'{name}.snapshot.json', snapshot)
    write_private(Path(out) / f'{name}.json', data)
    return data


def detail_link(browser, order_number):
    if not re.fullmatch(r'\d{8,}', order_number):
        raise ValueError('Invalid observed order number')
    browser.snapshot()
    # The site opens details in a new window; route that exact UI-generated URL
    # into an Orca tab. Restore window.open immediately, even if the click fails.
    expression = r'''(() => {
      const card=[...document.querySelectorAll('.orderCard-b731ca')].find(e=>
        e.querySelector('.orderMetas-4f212f')?.innerText.match(/\d{8,}/)?.[0]===ORDER);
      const button=card?.querySelector('.detailLink-7cef03');
      if(!button)throw Error('Observed order detail is absent');
      let found=null; const original=window.open;
      window.open=(url)=>{found=new URL(String(url),location.href).href;return null};
      try{button.click()}finally{window.open=original}
      return found;
    })()'''.replace('ORDER', json.dumps(order_number))
    url = browser.evaluate(expression)
    if not url:
        # Some service entries do not open a normal web detail. Retain the
        # list record and make the missing detail explicit in the manifest.
        browser.snapshot()
        return None
    if urlparse(url).scheme not in ('https', 'http'):
        return None
    host = urlparse(url).hostname or ''
    if not (host.endswith('.jd.com') or host.endswith('.jd.hk') or host in ('jd.com', 'jd.hk')):
        return None
    check_page(url, '')
    return url


def payment_from_web(rows, paid_at, evidence_file):
    kinds = {
        '商品总价': 'goods', '运费': 'fee', '税费': 'fee', '服务费': 'fee',
        '促销立减': 'discount', '优惠券': 'discount', '京豆': 'discount',
        '红包': 'discount', '支付立减': 'discount', '优惠': 'discount',
        'PLUS专享95折': 'discount', 'PLUS免运费': 'discount', '礼金': 'discount',
        '礼品卡和领货码': 'stored_value', '京东E卡': 'stored_value',
        'E卡': 'stored_value', '京东卡': 'stored_value', '礼品卡': 'stored_value',
        '余额': 'stored_value', '京东余额': 'stored_value',
    }
    parsed, cash, valid = [], [], True
    for row in rows:
        raw = row.get('raw', '')
        label = re.sub(r'\s+', '', row.get('label') or raw.split('：')[0]).rstrip('：:')
        value = row.get('value') or raw.split('：', 1)[-1]
        match = re.fullmatch(r'\s*([+\-−]?)\s*[¥￥]\s*([\d,]+(?:\.\d{1,2})?)\s*', value)
        if not match:
            valid = False
            parsed.append({'label': label, 'raw': raw, 'kind': 'unknown', 'amount': None})
            continue
        amount = money(match[2].replace(',', ''))
        if label == '实付款':
            cash.append(amount)
            continue
        kind = kinds.get(label, 'unknown')
        if Decimal(amount) and ((kind in ('discount', 'stored_value') and match[1] not in ('-', '−'))
                                or (kind in ('goods', 'fee') and match[1] in ('-', '−'))):
            valid = False
        parsed.append({'label': label, 'raw': raw, 'kind': kind, 'amount': amount})
    total = lambda kind: sum((Decimal(r['amount']) for r in parsed if r['kind'] == kind and r['amount']), Decimal(0))
    valid = valid and len(cash) == 1 and sum(r['kind'] == 'goods' for r in parsed) == 1
    valid = valid and len({r['label'] for r in parsed}) == len(parsed) and all(r['kind'] != 'unknown' for r in parsed)
    valid = valid and total('goods') + total('fee') - total('discount') - total('stored_value') == Decimal(cash[0])
    status = 'reconciled' if valid and paid_at else 'payment_not_confirmed' if valid else 'needs_review'
    return {'status': status, 'rows': parsed, 'evidence_file': evidence_file,
            'goods_total': money(total('goods')), 'fees': money(total('fee')),
            'discount_total': money(total('discount')), 'stored_value_payment': money(total('stored_value')),
            'cash_remainder': cash[0] if len(cash) == 1 else None,
            'order_payment_total': money(Decimal(cash[0]) + total('stored_value')) if status == 'reconciled' else None,
            'cash_method': None, 'formula': '现金支付 + 礼品卡等储值支付 = 商品总价 + 费用 - 优惠'}


def observation_from_web(card, detail, evidence_file):
    number = card['order_number']
    if not re.search(r'订单[号：:\s]*' + re.escape(number) + r'\b', detail['text']):
        raise ValueError('Detail order number does not match list')
    paid = re.search(r'付款时间[：:\s]*(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)', detail.get('payment_info', ''))
    paid_at = paid[1] if paid else None
    payment = payment_from_web(detail['payment_rows'], paid_at, evidence_file)
    products = [p for p in detail['products'] if p.get('title')]
    # Legacy service table: headers determine the columns, not fixed indexes.
    headers = detail.get('table_headers', [])
    if not products and '商品名称' in headers:
        for p in detail['products']:
            cells = p['cells']
            if len(cells) != len(headers):
                continue
            values = dict(zip(headers, cells))
            products.append({**p, 'title': values.get('商品名称'), 'sku': values.get('商品编号'),
                             'quantity': values.get('商品数量')})
    source = {'platform': 'jd', 'platform_name': '京东', 'order_number': number,
              'ordered_at': card['placed_at'], 'paid_at': paid_at, 'status': detail.get('status') or card['status'],
              'shop': None if card['merchant_label'] == '京东' else card['merchant_label'],
              'channel_label': card['merchant_label'], 'title': '；'.join(p['title'] for p in products),
              'selected_variant': '；'.join(p.get('variant') or '' for p in products) or None,
              'money': {'page_total': payment['cash_remainder'], 'page_total_label': '实付款'},
              'payment': payment, 'products': products, 'evidence_files': [evidence_file],
              'evidence_type': 'rendered_web_text', 'detail_url': public_detail_url(detail['url']),
              'missing_fields': ['品牌、型号及店铺需商品页或 App 证据补全']}
    return source


def public_detail_url(url):
    parts = urlparse(url)
    query = parse_qs(parts.query)
    return urlunparse(parts._replace(query=urlencode({'orderid': query['orderid'][0]}) if 'orderid' in query else '', fragment=''))


def collect_details(browser, out):
    out = Path(out)
    if not json.loads((out / 'validation.json').read_text()).get('allow_full_capture'):
        raise CapturePaused('Five-order comparison has not passed')
    progress_path = out / 'detail-index.json'
    progress = json.loads(progress_path.read_text()) if progress_path.exists() else {'orders': {}, 'complete': False}
    manifest = json.loads((out / 'list-index.json').read_text())
    for number, card in manifest['orders'].items():
        if progress['orders'].get(number, {}).get('status') in ('captured', 'missing_web_link'):
            continue
        if (out / 'STOP').exists():
            raise CapturePaused('STOP file present')
        if not card.get('detail_url'):
            progress['orders'][number] = {'status': 'missing_web_link', 'needs_app_fallback': True}
            write_private(progress_path, progress)
            continue
        browser.call('goto', '--url', card['detail_url'])
        time.sleep(3)
        name = f'details/{number}'
        data = capture(browser, out, name, 'detail')
        # An in-flight blank detail is retried without navigating or clicking.
        if not data.get('products') and number not in data['text']:
            time.sleep(3)
            data = capture(browser, out, name, 'detail')
        try:
            observation = observation_from_web(card, data, name+'.json')
        except ValueError:
            progress['orders'][number] = {'status': 'unsupported_detail', 'file': name+'.json'}
        else:
            write_private(out / f'observations/{number}.json', observation)
            progress['orders'][number] = {'status': 'captured', 'file': name+'.json',
                'product_count': len(observation['products']), 'payment_status': observation['payment']['status']}
        write_private(progress_path, progress)
        browser.after_navigation()
        counts = {s: sum(v['status'] == s for v in progress['orders'].values()) for s in ('captured','missing_web_link','unsupported_detail')}
        print(json.dumps({'detail_progress': counts, 'queued': len(manifest['orders'])}), flush=True)
    progress['complete'] = manifest['all_periods_complete'] and all(v['status'] == 'captured' for v in progress['orders'].values())
    progress['web_queue_processed'] = True
    write_private(progress_path, progress)
    return progress


def collect_products(browser, out):
    """Enrich only exact SKUs observed in captured order-detail product links."""
    out = Path(out)
    products = {}
    for path in sorted((out / 'observations').glob('*.json')):
        for product in json.loads(path.read_text()).get('products', []):
            sku, url = product.get('sku'), product.get('product_url')
            if sku and url and urlparse(url).hostname == 'item.jd.com' and urlparse(url).path == f'/{sku}.html':
                products[sku] = url
    for sku, url in products.items():
        path = out / f'products/{sku}.json'
        if path.exists() and json.loads(path.read_text()).get('status') != 'verification_required':
            continue
        if (out / 'STOP').exists():
            raise CapturePaused('STOP file present')
        browser.call('goto', '--url', url)
        time.sleep(8)
        browser.snapshot()
        has_parameters = browser.evaluate('!!document.querySelector(".parameter")')
        if has_parameters:
            # This parameter panel is a hover control; its real UI mouseover
            # expands the rendered specification table without purchasing.
            browser.evaluate('document.querySelector(".parameter").dispatchEvent(new MouseEvent("mouseover",{bubbles:true}))')
        snapshot = browser.snapshot()
        data = browser.evaluate(r'''({url:location.href,
            shop:document.querySelector('.top-name')?.innerText,
            parameters:[...document.querySelectorAll('.attribute .list .item')]
              .filter(e=>e.getClientRects().length).map(e=>({
                label:e.querySelector('.label')?.innerText,value:e.querySelector('.value')?.innerText
              }))})''')
        data['sku'] = sku
        data['current_product_page'] = True
        data['captured_at'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
        values = {r.get('label'):r.get('value') for r in data['parameters']}
        data['status'] = 'matched_sku' if values.get('商品编号') == sku else 'unavailable_or_unsupported'
        write_private(out/f'products/{sku}.snapshot.json', snapshot)
        write_private(path, data)
        browser.after_navigation()
        print(json.dumps({'product_parameters':sku,'status':data['status']}),flush=True)
    return len(products)


def collect_list_images(browser, out):
    """Scroll already observed list pages to load their real 500px images."""
    out = Path(out)
    manifest = json.loads((out / 'list-index.json').read_text())
    pages = [p['file'] for period in manifest['periods'].values() for p in period['pages']]
    for i, filename in enumerate(pages, 1):
        target = 'list-images/' + Path(filename).stem
        if (out / (target + '.json')).exists():
            continue
        if (out / 'STOP').exists():
            raise CapturePaused('STOP file present')
        original = json.loads((out / filename).read_text())
        browser.call('goto', '--url', original['url'])
        time.sleep(3)
        browser.snapshot()
        before = browser.evaluate(LIST_EXPRESSION)
        expected = {c['order_number'] for c in original['cards']}
        if expected != {c['order_number'] for c in before['cards']}:
            raise CapturePaused('List changed while refreshing images; retain original evidence')
        # Real scrolling triggers JD's lazy renderer; no private app state or
        # fabricated CDN transformations are used.
        count = browser.evaluate('document.querySelectorAll(".goodImg-5d650c").length')
        for position in dict.fromkeys([*range(0, count, 3), max(0, count - 1)]):
            browser.evaluate('''(()=>{document.querySelectorAll('.goodImg-5d650c')[''' + str(position) + ''']
              ?.scrollIntoView({block:'center',behavior:'instant'});
              window.dispatchEvent(new Event('scroll'));})()''')
            time.sleep(.35)
        data = capture(browser, out, target, 'list')
        if expected != {c['order_number'] for c in data['cards']}:
            (out / (target + '.json')).unlink()
            raise CapturePaused('List changed during image refresh')
        browser.after_navigation()
        print(json.dumps({'image_pages': i, 'total_pages': len(pages),
                          'images':sum(bool(p.get('image_url')) for c in data['cards'] for p in c['products'])}), flush=True)
    return len(pages)


def collect_lists(browser, out):
    """Visit each *observed* year option, checkpointing every rendered page."""
    out = Path(out)
    validation = json.loads((out / 'validation.json').read_text())
    if not validation.get('allow_full_capture'):
        raise CapturePaused('Five-order comparison has not passed')
    browser.snapshot()
    if not browser.evaluate('!!document.querySelector(".selectList-53e25e")'):
        browser.evaluate('document.querySelector(".select-473145").click()')
    browser.snapshot()
    periods = browser.evaluate('[...document.querySelectorAll(".item-deb94d")].map(e=>e.innerText)')
    periods = [p for p in periods if p != '近3个月订单']
    if not periods or '今年内订单' not in periods:
        raise CapturePaused('Year filter is not recognized')
    manifest_path = out / 'list-index.json'
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {'orders': {}, 'periods': {}, 'all_periods_complete': False}
    for period in periods:
        if manifest['periods'].get(period, {}).get('complete'):
            continue
        if not browser.evaluate('!!document.querySelector(".selectList-53e25e")'):
            browser.evaluate('document.querySelector(".select-473145").click()')
        browser.snapshot()
        browser.before_navigation()
        browser.evaluate('(()=>{const e=[...document.querySelectorAll(".item-deb94d")].find(e=>e.innerText===' + json.dumps(period) + ');if(!e)throw Error("Period absent");e.click()})()')
        time.sleep(3)
        previous = None
        pages = []
        for page_number in range(1, 1001):
            name = f'lists/{period}-{page_number:03d}'
            data = capture(browser, out, name, 'list')
            browser.after_navigation()
            if data['period'] != period:
                raise CapturePaused('Year selection did not take effect')
            signature = tuple(c['order_number'] for c in data['cards'])
            single_page = page_number == 1 and data['page'] is None and not data['next_enabled']
            if signature == previous or (data['cards'] and data['page'] != str(page_number) and not single_page):
                raise CapturePaused('Pagination stalled; evidence retained')
            if not data['cards'] and not re.search(r'暂无|没有.*订单|未找到', data['text']):
                raise CapturePaused('Empty or unsupported list layout')
            for card in data['cards']:
                number = card['order_number']
                if number not in manifest['orders']:
                    url = detail_link(browser, number) if card['has_detail'] else None
                    manifest['orders'][number] = {**card, 'detail_url': url, 'list_evidence': name+'.json', 'period': period, 'page': page_number}
                    write_private(manifest_path, manifest)
            pages.append({'file': name+'.json', 'order_count': len(data['cards']), 'page': page_number})
            complete = not data['next_enabled']
            manifest['periods'][period] = {'complete': complete, 'pages': pages}
            manifest['last_checkpoint'] = {'period': period, 'page': page_number}
            write_private(manifest_path, manifest)
            print(json.dumps({'period': period, 'page': page_number, 'orders': len(manifest['orders']), 'period_complete': complete}, ensure_ascii=False), flush=True)
            if complete:
                break
            previous = signature
            browser.snapshot()
            browser.before_navigation()
            browser.evaluate('(()=>{const e=document.querySelector(".nextBtn-06264f");if(!e||e.disabled)throw Error("No next page");e.click()})()')
            time.sleep(3)
        else:
            raise CapturePaused('Page limit reached')
    manifest['all_periods_complete'] = all(manifest['periods'].get(p, {}).get('complete') for p in periods)
    write_private(manifest_path, manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=['list', 'detail', 'all-lists', 'all-details', 'all-products', 'all-list-images'])
    parser.add_argument('--page', required=True)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--name')
    args = parser.parse_args()
    try:
        with collector_lock(args.out):
            if (args.out / 'STOP').exists():
                raise CapturePaused('STOP file present; resolve the recorded pause before resuming')
            policy = {'interval':30,'max_interval':120} if args.kind == 'all-products' else {}
            browser = Orca(args.page, pacer=CapturePacer(args.out, args.kind, **policy))
            collectors = {'all-lists':collect_lists,'all-details':collect_details,
                          'all-products':collect_products,'all-list-images':collect_list_images}
            if args.kind in collectors:
                collectors[args.kind](browser, args.out)
                return
            if not args.name:
                parser.error('--name is required for individual captures')
            data = capture(browser, args.out, args.name, args.kind)
            print(json.dumps({'saved': args.name, 'rows': len(data.get('cards', data.get('products', [])))}, ensure_ascii=False))
    except CollectorBusy as error:
        parser.exit(2,str(error)+'\n')
    except CapturePaused as error:
        record_pause(args.out, args.page, args.kind, str(error))
        parser.exit(2,'Capture paused: '+str(error)+'\n')


if __name__ == '__main__':
    main()
