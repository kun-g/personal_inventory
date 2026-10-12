import pytest

from scripts.order_intake.jd_web import (
    CapturePaused, check_page, observation_from_web, payment_from_web, public_detail_url,
)


def rows(*pairs):
    return [{'label': label+'：', 'value': value, 'raw': label+'：\n'+value} for label, value in pairs]


def test_card_payment_is_not_discount_and_shipping_waiver_is_preserved():
    result = payment_from_web(rows(('商品总价','¥80.00'), ('运费','+ ¥6.00'),
        ('PLUS免运费','- ¥6.00'), ('优惠券','- ¥10.00'),
        ('礼品卡和领货码','- ¥65.00'), ('实付款','¥5.00')), '2026-01-01 00:00:01', 'detail.json')
    assert result['status'] == 'reconciled'
    assert result['order_payment_total'] == '70.00'
    assert result['discount_total'] == '16.00'
    assert result['stored_value_payment'] == '65.00'


@pytest.mark.parametrize('bad_rows', [
    rows(('商品总价','¥100'), ('礼品卡和领货码','- ¥90'), ('实付款','¥0')),
    rows(('商品总价','¥100'), ('未知补贴','- ¥100'), ('实付款','¥0')),
    rows(('商品总价','¥100'), ('礼品卡和领货码','+ ¥100'), ('实付款','¥0')),
    rows(('商品总价','¥100'), ('优惠券','- ¥10'), ('优惠券','- ¥10'), ('实付款','¥80')),
    rows(('商品总价','¥100')),
])
def test_inconsistent_incomplete_or_unrecognized_payment_stays_unknown(bad_rows):
    p = payment_from_web(bad_rows, '2026-01-01 00:00:01', 'detail.json')
    assert p['status'] == 'needs_review'
    assert p['order_payment_total'] is None


def test_amount_due_without_payment_confirmation_is_not_paid():
    p = payment_from_web(rows(('商品总价','¥100'), ('实付款','¥100')), None, 'detail.json')
    assert p['status'] == 'payment_not_confirmed'
    assert p['order_payment_total'] is None


@pytest.mark.parametrize('url,text', [
    ('https://passport.jd.com/login',''),
    ('https://order.jd.com/','请完成验证'),
    ('https://order.jd.com/','拖动滑块'),
    ('https://cfe.m.jd.com/privatedomain/risk_handler/03101900/',''),
    ('https://item.jd.com/123.html','验证一下，购物无忧'),
    ('https://item.jd.com/123.html','快速验证'),
    ('https://jd.com.attacker.invalid/',''),
])
def test_login_challenges_and_foreign_destinations_pause(url,text):
    with pytest.raises(CapturePaused):
        check_page(url,text)


def test_legacy_table_identity_is_read_by_header_without_exporting_address_or_token():
    card = {'order_number':'12345678','placed_at':'2026-01-01 00:00:00','status':'完成','merchant_label':'京东'}
    detail = {'text':'订单号：12345678\n私人收货地址', 'url':'https://details.jd.com/normal/item.action?orderid=12345678&PassKey=secret',
              'payment_rows':[], 'table_headers':['商品编号','商品名称','商品数量'],
              'products':[{'cells':['99887766','示例权益','1']}]}
    s = observation_from_web(card,detail,'detail.json')
    assert s['products'][0]['title'] == '示例权益'
    assert s['shop'] is None
    assert '私人收货地址' not in str(s)
    assert 'secret' not in str(s)
    assert s['payment']['order_payment_total'] is None
    with pytest.raises(ValueError):
        observation_from_web({**card,'order_number':'12345679'},detail,'detail.json')


def test_public_source_link_drops_session_query_fields():
    assert public_detail_url('https://details.jd.com/normal/item.action?orderid=12345678&PassKey=secret') == 'https://details.jd.com/normal/item.action?orderid=12345678'


def test_preview_matches_sku_when_order_list_and_detail_titles_differ():
    from scripts.order_intake.jd_web_report import preview_urls
    detail = {'sku':'12345', 'title':'简短标题', 'image_url':'https://img10.360buyimg.com/N1/s60x60_detail.jpg'}
    listing = [
        {'title':'完整营销标题', 'product_url':'https://item.jd.com/12345.html?tracking=1',
         'image_url':'https://img10.360buyimg.com/n0/s500x500_list.jpg'},
        {'title':'简短标题', 'product_url':'https://item.jd.com/98765.html',
         'image_url':'https://img10.360buyimg.com/n0/s500x500_wrong_variant.jpg'},
    ]
    assert preview_urls(detail, listing) == [listing[0]['image_url'], detail['image_url']]


def test_cached_small_image_is_marked_and_not_enlarged_in_report(tmp_path):
    import hashlib
    from PIL import Image
    from scripts.order_intake.jd_web_report import download_preview
    from scripts.order_intake.purchase_report import render_report, validate_evidence
    from scripts.order_intake.purchases import normalize_purchases
    url = 'https://img10.360buyimg.com/N1/s60x60_example.jpg'
    name = 'web/images/' + hashlib.sha256(url.encode()).hexdigest()[:24] + '.jpg'
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    Image.new('RGB', (60,60), 'white').save(path)
    preview = download_preview(url, tmp_path)
    assert preview['low_resolution']
    r = normalize_purchases([{'platform':'jd','platform_name':'京东','order_number':'12345','title':'测试商品',
        'money':{},'evidence_files':[name]}], {'jd:12345':{'items':[{'key':'main','preview':preview}]}})
    validate_evidence(r,tmp_path)
    page = render_report(r,tmp_path,tmp_path)
    assert 'width:30px;max-width:100%;height:auto' in page
    assert '仅有小缩略图，清晰图待补' in page


def test_sibling_collector_preserves_original_verification_pause(tmp_path):
    import json
    from scripts.order_intake.jd_web import record_pause
    record_pause(tmp_path, 'product-tab', 'all-products', 'Verification required')
    record_pause(tmp_path, 'detail-tab', 'all-details', 'STOP file present')
    assert (tmp_path/'STOP').read_text() == 'Verification required\n'
    assert json.loads((tmp_path/'pause.json').read_text())['page'] == 'product-tab'


def test_pacing_adapts_to_page_time_and_survives_restart(tmp_path):
    import json
    from scripts.order_intake.jd_web import CapturePacer
    now = [100.0]
    sleeps = []
    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds
    for expected, duration in [(100,4), (124,20), (155.2,4)]:
        pacer = CapturePacer(tmp_path, 'details', clock=lambda: now[0], sleep=sleep)
        pacer.before_visit()
        assert now[0] == pytest.approx(expected)
        now[0] += duration
        pacer.finish_visit()
    state = json.loads((tmp_path/'pace.json').read_text())
    assert state['smoothed_load_seconds'] == pytest.approx(7.36)
    assert state['next_visit_at'] == pytest.approx(186.4)
    CapturePacer(tmp_path, 'products', interval=30, max_interval=120,
                 clock=lambda: now[0], sleep=sleep).before_visit()
    assert now[0] == pytest.approx(186.4)
    assert max(sleeps) <= 5


def test_healthy_pages_do_not_trigger_fixed_batch_breaks(tmp_path):
    from scripts.order_intake.jd_web import CapturePacer
    now = [100.0]
    def sleep(seconds):
        now[0] += seconds
    pacer = CapturePacer(tmp_path, 'details', clock=lambda:now[0], sleep=sleep)
    starts = []
    for _ in range(21):
        pacer.before_visit()
        starts.append(now[0])
        now[0] += 4
        pacer.finish_visit()
    assert all(b-a == pytest.approx(24) for a,b in zip(starts,starts[1:]))


def test_stop_during_cooldown_prevents_next_visit(tmp_path):
    from scripts.order_intake.jd_web import CapturePacer, write_private
    write_private(tmp_path/'pace.json', {'next_visit_at':100})
    def sleep(seconds):
        (tmp_path/'STOP').write_text('User stopped capture')
    with pytest.raises(CapturePaused):
        CapturePacer(tmp_path, 'details', clock=lambda:0, sleep=sleep).before_visit()


def test_second_collector_is_rejected_without_stopping_running_collector(tmp_path):
    from scripts.order_intake.jd_web import collector_lock, CollectorBusy
    with collector_lock(tmp_path):
        with pytest.raises(CollectorBusy):
            with collector_lock(tmp_path):
                pytest.fail('Second collector acquired lock')
        assert not (tmp_path/'STOP').exists()
    with collector_lock(tmp_path):
        pass


def test_report_can_reuse_cached_images_without_network(tmp_path, monkeypatch):
    import hashlib
    from PIL import Image
    from scripts.order_intake import jd_web_report
    url = 'https://img10.360buyimg.com/n0/s500x500_example.jpg'
    path = tmp_path/'web/images'/ (hashlib.sha256(url.encode()).hexdigest()[:24]+'.jpg')
    path.parent.mkdir(parents=True)
    Image.new('RGB',(500,500),'white').save(path)
    monkeypatch.setattr(jd_web_report, 'urlopen', lambda *a,**k: pytest.fail('Unexpected network'))
    assert jd_web_report.download_preview(url, tmp_path, allow_download=False)['image_width'] == 500
    assert jd_web_report.download_preview(url+'?uncached=1', tmp_path, allow_download=False) is None


@pytest.mark.parametrize('verification', [False, True])
def test_serial_runner_finishes_details_first_and_stops_pipeline_on_verification(tmp_path, monkeypatch, verification):
    from scripts.order_intake import jd_web_run
    from scripts.order_intake.jd_web import write_private
    out = tmp_path/'web'
    write_private(out/'session.json', {'detail_page':'detail-tab','product_page':'product-tab'})
    visits, statuses = [], []
    class FakeProgress:
        def __init__(self, root):
            self.out = out
            self.stage = 'details'
        def update(self, force=False, status='running', reason=None):
            statuses.append(status)
    def details(browser, output):
        visits.append(('details', browser.pacer.interval))
        if verification:
            raise CapturePaused('Verification required')
        return {'complete':False}
    def products(browser, output):
        visits.append(('products', browser.pacer.interval))
    monkeypatch.setattr(jd_web_run, 'Progress', FakeProgress)
    monkeypatch.setattr(jd_web_run, 'collect_details', details)
    monkeypatch.setattr(jd_web_run, 'collect_products', products)
    assert jd_web_run.run(tmp_path) == (2 if verification else 0)
    assert visits == ([('details',18)] if verification else [('details',18),('products',30)])
    assert statuses[-1] == ('paused' if verification else 'finished_with_gaps')
    assert (out/'STOP').exists() == verification
