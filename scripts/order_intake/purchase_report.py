"""Build a compact, locally viewable purchase report from JD detail evidence.

python -m scripts.order_intake.purchase_report --details DIR --review JSON --out DIR
No network, image rewriting, account actions, or inventory writes.
"""
import argparse
import hashlib
import html
import json
import os
from pathlib import Path
import re
from urllib.parse import quote

from .purchases import money, normalize_purchases
from .payment_details import parse_payment_details


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def source_file(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f'Invalid evidence path: {name}')
    return path


def ocr_for(root, name):
    return read_json(source_file(root, str(Path(name).with_suffix('.ocr.json'))))


def jd_observations(root):
    """Adapter for the detail collector's raw OCR, not the old amount field.

    Identity remains a draft until reviewed. Financial labels are parsed only
    within the actual amount row, never from snapshot advertising prices.
    """
    manifest = read_json(root / 'details.json')
    supplement_path = root / 'supplemental.json'
    supplements = read_json(supplement_path).get('orders', {}) if supplement_path.exists() else {}
    known = {'jd:' + o.get('fields', {}).get('number', '') for o in manifest['orders']}
    if set(supplements) - known:
        raise ValueError('Supplemental evidence refers to an unknown order')
    observations = []
    for order in manifest['orders']:
        if order.get('duplicateOf') or not order.get('detailImages'):
            continue
        fields = order.get('fields', {})
        if not fields.get('number'):
            raise ValueError('An order lacks a stable number; review before rendering')
        extra = supplements.get('jd:' + fields['number'], {})
        facts = {'platform': 'jd', 'platform_name': '京东', 'order_number': fields['number'],
                 'ordered_at': re.sub(r'[/.]', '-', fields.get('placedAt', '')) or None,
                 'paid_at': re.sub(r'[/.]', '-', fields.get('paidAt', '')) or None,
                 'status': order.get('listStatus'), 'shop': None, 'title': None,
                 'selected_variant': None, 'money': {'currency': 'CNY'},
                 'evidence_files': [], 'identity_status': 'needs_review'}
        totals, discounts = set(), set()
        for filename in order['detailImages']:
            ocr = ocr_for(root, filename)
            lines = ocr['lines']
            header = any(re.sub(r'\s+', '', l['text']) == '京东延保订单' and l['box'][1] < ocr['height'] * .2 for l in lines)
            title = ''.join(l['text'] for l in lines if l['box'][0] < ocr['width'] * .75
                            and ocr['height'] * .2 < l['box'][1] < ocr['height'] * .28)
            body = ''.join(l['text'] for l in lines)
            if header and '回购补贴' in re.sub(r'\s+', '', title) and '补贴奖励' in body:
                facts.update(record_kind='nonphysical', nonphysical_kind='buyback_subsidy_entitlement',
                             exclusion_reason='回购补贴权益，没有新增实物', title=title,
                             classification_basis=[{'file': filename, 'quote': '京东延保订单 / 回购补贴 / 补贴奖励'}])
                if related := re.search(r'由订单\s*(\d+)\s*免费赠送', body):
                    facts['related_source_order_id'] = 'jd:' + related[1]
            for line in lines:
                text = re.sub(r'\s+', '', line['text'])
                if re.match(r'^(实付款|实付|应付款|订单金额)', text):
                    row = ''.join(l['text'] for l in sorted(
                        [l for l in lines if abs(l['box'][1] - line['box'][1]) < max(16, line['box'][3] * .65)],
                        key=lambda l: l['box'][0]))
                    row = re.sub(r'\s+', '', row).replace(',', '')
                    amount = re.search(r'(合计|实付款|实付|应付款|订单金额)[：:]?[¥￥Y](\d+(?:\.\d+)?)', row)
                    discount = re.search(r'共减[：:]?[¥￥Y](\d+(?:\.\d+)?)', row)
                    if amount:
                        totals.add((amount[1], money(amount[2])))
                    if discount:
                        discounts.add(money(discount[1]))
                if '旗舰店' in text and line['box'][1] < ocr['height'] * .42:
                    facts['shop'] = re.sub(r'^自营\s*', '', line['text']).strip()
            facts['evidence_files'].append(filename)
        # Never silently select among contradictory financial observations.
        facts['money_conflict'] = len({v for _, v in totals}) > 1 or len(discounts) > 1
        if not facts['money_conflict']:
            if totals:
                label, amount = sorted(totals)[0]
                facts['money'].update(page_total=amount, page_total_label=label)
            if discounts:
                facts['money']['page_reduction'] = next(iter(discounts))
        payments = []
        for filename in order.get('paymentImages', []) + extra.get('paymentImages', []):
            parsed = parse_payment_details(ocr_for(root, filename), filename)
            if parsed:
                payments.append(parsed)
            facts['evidence_files'].append(filename)
        if payments:
            signatures = {json.dumps({k: v for k, v in p.items() if k != 'evidence_file'}, sort_keys=True) for p in payments}
            facts['payment'] = payments[-1] if len(signatures) == 1 else {'status': 'conflicting_observations', 'observations': payments}
            if facts['payment'].get('status') == 'reconciled' and not facts['paid_at']:
                facts['payment']['status'] = 'payment_not_confirmed'
                facts['payment']['calculated_amount_due'] = facts['payment']['order_payment_total']
                facts['payment']['order_payment_total'] = None
        for filename in order.get('snapshotImages', []) + extra.get('snapshotImages', []):
            ocr = ocr_for(root, filename)
            selected = [l['text'] for l in ocr['lines'] if l['text'].startswith('已选')]
            if selected:
                facts['selected_variant'] = re.sub(r'^已选\s*[：:]?\s*', '', selected[0])
            # A stable title region in the currently observed JD snapshot layout.
            title_lines = [l['text'] for l in ocr['lines']
                           if ocr['height'] * .48 < l['box'][1] < ocr['height'] * .57
                           and l['box'][0] < ocr['width'] * .12]
            if title_lines:
                facts['title'] = ''.join(title_lines)
            facts['evidence_files'].append(filename)
        observations.append(facts)
    return observations


def esc(value):
    return html.escape(str(value if value is not None and value != '' else '未显示'), quote=True)


def validate_evidence(report, root):
    sources = {s['id']: s for s in report['source_orders']}
    for item in report['items']:
        allowed = set(sources[item['source_order_id']]['evidence_files'])
        evidence = list(item['evidence']) + ([item['preview']] if item['preview'] else [])
        if len(item['evidence']) > 2:
            raise ValueError('Select at most two key evidence views per item')
        for entry in evidence:
            if entry['file'] not in allowed:
                raise ValueError('Evidence must belong to the item source order')
            path = source_file(root, entry['file'])
            if entry.get('type') == 'text':
                entry['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
                continue
            if entry.get('type') == 'image':
                from PIL import Image
                with Image.open(path) as im:
                    width, height = im.size
                entry.update(crop=[0, 0, width, height], image_width=width, image_height=height,
                             sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                continue
            ocr = ocr_for(root, entry['file'])
            x, y, w, h = entry['crop']
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > ocr['width'] or y + h > ocr['height']:
                raise ValueError('Crop lies outside the source screenshot')
            entry.update(image_width=ocr['width'], image_height=ocr['height'],
                         sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def render_report(report, root, out):
    sources = {s['id']: s for s in report['source_orders']}

    def source_url(filename):
        return quote(os.path.relpath(source_file(root, filename), out), safe='/')

    def crop(entry, css_class=''):
        if not entry:
            return '<div class="no-photo">商品图片待补</div>'
        x, y, w, h = entry['crop']
        if entry.get('type') == 'image':
            # Keep two source pixels per CSS pixel on Retina; never enlarge a
            # 60px order thumbnail into a full-size product illustration.
            note = '<small>仅有小缩略图，清晰图待补</small>' if entry.get('low_resolution') else ''
            return (f'<a class="product-photo" href="{source_url(entry["file"])}" target="_blank" rel="noopener" '
                    f'style="display:flex;min-height:178px;align-items:center;justify-content:center;padding:8px">'
                    f'<img loading="lazy" src="{source_url(entry["file"])}" '
                    f'alt="{esc(entry.get("label", "商品参考图"))}" '
                    f'style="display:block;width:{w / 2:g}px;max-width:100%;height:auto"></a>{note}')
        # CSS viewport only: the original evidence bytes are never modified.
        return (f'<div class="crop {css_class}" style="aspect-ratio:{w}/{h}">'
                f'<img loading="lazy" src="{source_url(entry["file"])}" alt="{esc(entry.get("label", "商品参考图"))}" '
                f'style="width:{100 * entry["image_width"] / w:.5f}%;left:{-100*x/w:.5f}%;top:{-100*y/h:.5f}%"></div>')

    def datum(label, value):
        return f'<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>'

    def item_html(item, child=False):
        source = sources[item['source_order_id']]
        acquisition = item['acquisition']
        gift = acquisition['kind'] in ('gift_with_purchase', 'gift')
        label = {'purchase': '实物订单', 'gift_with_purchase': '随购赠品 · 分开发货',
                 'gift': '赠品', 'unknown': '商品记录 · 待核对'}[acquisition['kind']]
        q = item['quantity']
        ordered = f'{q["ordered"]} {q["unit"] or ""}' if q['ordered'] is not None else None
        facts = [datum('品牌', item['brand']), datum('型号', item['model']),
                 datum('订单选款', item['selected_variant']), datum('订单数量', ordered),
                 datum('购买渠道', f'{source["platform_name"]} · {source.get("shop") or "店铺未显示"}'),
                 datum('下单时间', source.get('ordered_at')),
                 datum('订单状态', source.get('status')), datum('分类', item['category'])]
        for key, value in item['properties'].items():
            facts.append(datum(key, value))
        if item['package_contents']:
            facts.append(datum('包装内含', '；'.join(item['package_contents'])))
        money = source['money']
        amount = '未显示' if money['page_total'] is None else f'¥{money["page_total"]}'
        monetary = f'来源订单页面{esc(money["page_total_label"] or "金额")}：{amount}'
        payment = source.get('payment')
        if money['page_reduction'] is not None:
            explanation = '含优惠与礼品卡等抵扣' if payment and payment.get('status') == 'reconciled' else '优惠与支付抵扣尚未拆分'
            monetary += f' · 页面共减：¥{money["page_reduction"]}（{explanation}）'
        payment_html = ''
        if payment and payment.get('status') == 'reconciled':
            cash_label = (payment.get('cash_method') or '现金渠道') + '支付'
            payment_html = '<dl class="payment-facts">' + ''.join([
                datum('商品总价', f'¥{payment["goods_total"]}'), datum('运费等费用', f'¥{payment["fees"]}'),
                datum('优惠合计', f'¥{payment["discount_total"]}'), datum(cash_label, f'¥{payment["cash_remainder"]}'),
                datum('礼品卡等支付', f'¥{payment["stored_value_payment"]}'),
            ]) + '</dl>'
            payment_html += '<small>实际支付 = 现金渠道支付 + 礼品卡等储值支付；礼品卡不算优惠。</small>'
            if payment.get('evidence_file'):
                payment_label = '查看金额明细网页证据' if payment['evidence_file'].endswith('.json') else '查看金额明细原图'
                payment_html += f'<small><a href="{source_url(payment["evidence_file"])}" target="_blank">{payment_label}</a></small>'
        if item['allocated_cost'] is not None:
            cost = f'已核对购入成本：¥{item["allocated_cost"]}'
        elif gift:
            cost = '随主商品取得；赠品成本未单独分摊'
        elif payment and payment.get('status') == 'reconciled':
            cost = f'订单实际支付：¥{payment["order_payment_total"]}（含礼品卡等储值支付）'
        else:
            cost = '实际购入成本待核对付款构成'
        notes = ''.join(f'<li>{esc(note)}</li>' for note in item['notes'])
        evidence = ''.join((f'<p><a href="{source_url(e["file"])}" target="_blank">{esc(e.get("label", "网页文字证据"))}</a></p>'
                           if e.get('type') == 'text' else
                           f'<figure>{crop(e)}<figcaption>{esc(e.get("label"))} · '
                           f'<a href="{source_url(e["file"])}" target="_blank">原图</a></figcaption></figure>')
                           for e in item['evidence'])
        return (f'<article class="item {"child" if child else ""}" id="{esc(item["id"])}">'
                f'<div class="item-top"><div class="preview">{crop(item["preview"])}</div><div class="identity">'
                f'<span class="tag {"gift" if gift else ""}">{label}</span><h2>{esc(item["name"])}</h2>'
                f'<dl>{"".join(facts)}</dl></div></div><div class="money"><strong>{cost}</strong>'
                f'{payment_html}<small>{monetary}</small></div>'
                f'{"<ul class=notes>" + notes + "</ul>" if notes else ""}'
                f'<details class="evidence"><summary>核对依据 · {len(item["evidence"])} 条证据 · 订单 {esc(source["order_number"])}</summary>'
                f'<p class="raw-title">商品原名：{esc(item["raw_title"])}</p><div class="evidence-grid">{evidence}</div></details></article>')

    roots = [i for i in report['items'] if not i['acquisition'].get('parent_item_id')]
    roots.sort(key=lambda i: sources[i['source_order_id']].get('ordered_at') or '', reverse=True)
    groups = []
    for root_item in roots:
        children = [i for i in report['items'] if i['id'] != root_item['id'] and i['acquisition']['group_id'] == root_item['id']]
        groups.append('<section class="purchase">' + item_html(root_item)
                      + ''.join('<div class="relation">↳ 随上方商品取得 · '
                                + ('用户已确认关联' if any(b.get('type') == 'user_confirmed' for b in i['acquisition'].get('basis', [])) else '已记录关联依据')
                                + '</div>' + item_html(i, True)
                                for i in children) + '</section>')
    excluded = ''.join(f'<li><strong>{esc(r["title"])}</strong><span>{esc(r["reason"])}</span>'
                       f'<small>来源订单 {esc(sources[r["source_order_id"]]["order_number"])}'
                       f'{" · 关联订单 " + esc(r["related_source_order_id"].split(":", 1)[1]) if r.get("related_source_order_id") else ""}</small></li>'
                       for r in report['excluded_records'])
    gifts = sum(i['acquisition']['kind'].startswith('gift') for i in report['items'])
    has_drafts = any(not i['reviewed'] for i in report['items'])
    group_label = '组待整理记录' if has_drafts else '组实物记录'
    item_label = '条商品记录' if has_drafts else '项实物'
    scope_note = report.get('scope_note') or f'已打开并复核的 {len(report["source_orders"])} 笔订单详情。全部历史详情尚未采齐。'
    image_note = report.get('image_note') or '商品图来自下单时交易快照，展示区域经过裁切；原始证据保留。'
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>购买记录 · 实物整理</title><style>
:root{{--ink:#17342d;--muted:#61766e;--line:#dae4dc;--paper:#fffefa;--bg:#eef2ec;--accent:#195b47}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif}}main{{max-width:1180px;margin:40px auto;padding:0 28px 60px}}header{{padding:16px 0 26px}}.eyebrow{{font-size:12px;letter-spacing:.18em;color:var(--accent)}}h1{{font-size:34px;line-height:1.2;margin:10px 0 15px;letter-spacing:-.03em}}header p{{color:var(--muted);max-width:840px}}.stats{{display:flex;gap:10px;flex-wrap:wrap}}.stats span{{background:#dde8dc;padding:8px 14px;border-radius:7px}}.stats b{{font-size:21px;margin-right:5px}}a{{color:var(--accent)}}nav{{display:flex;gap:20px;font-size:13px;margin:18px 0}}.purchase{{background:var(--paper);border:1px solid var(--line);border-radius:14px;margin:0 0 22px;overflow:hidden}}.item{{padding:24px}}.item-top{{display:grid;grid-template-columns:180px 1fr;gap:24px}}.preview{{background:#fff;border:1px solid #e7ebe5;border-radius:9px;overflow:hidden;align-self:start}}.crop{{position:relative;overflow:hidden;width:100%;background:white}}.crop img{{position:absolute;max-width:none;height:auto}}.tag{{display:inline-block;font-size:11px;padding:2px 8px;background:#e7efe8;border-radius:4px;color:#3b6452}}.tag.gift{{background:#eee6d4;color:#7b5c18}}h2{{font-size:23px;line-height:1.3;margin:7px 0 16px}}dl{{display:grid;grid-template-columns:1fr 1fr;gap:8px 26px;margin:0}}dl>div{{display:grid;grid-template-columns:72px 1fr;gap:7px}}dt{{color:var(--muted);font-size:12px;padding-top:2px}}dd{{margin:0;font-size:14px;overflow-wrap:anywhere}}.money{{margin:18px 0 0;padding:11px 14px;border-left:3px solid #b5cbb5;background:#f3f5ee;font-size:13px}}small{{display:block;color:var(--muted);font-size:12px}}.notes{{margin:12px 0;padding-left:20px;color:#806024;font-size:13px}}.evidence{{margin-top:16px;border-top:1px solid var(--line);padding-top:11px}}summary{{cursor:pointer;color:var(--muted);font-size:12px}}.raw-title{{font-size:12px;color:var(--muted)}}.evidence-grid{{display:grid;grid-template-columns:1fr 1fr;gap:15px}}figure{{margin:0}}figcaption{{font-size:11px;color:var(--muted);padding-top:6px}}.relation{{border-top:1px dashed #cbd6c7;padding:12px 24px 0;font-size:12px;color:#7b5c18;background:#fbf9f1}}.child{{background:#fbf9f1;padding-top:14px}}.child h2{{font-size:19px}}.child .item-top{{grid-template-columns:120px 1fr}}.excluded{{padding:20px 24px;background:#e8ece5;border-radius:12px}}.excluded summary{{font-size:14px;font-weight:600}}.excluded ul{{padding-left:20px}}.excluded span{{display:block;font-size:13px}}footer{{color:var(--muted);font-size:12px;margin-top:25px}}.no-photo{{padding:45px 10px;color:#9ba69e;font-size:12px;text-align:center}}
@media(max-width:760px){{main{{padding:0 14px;margin-top:20px}}.item{{padding:17px}}.item-top,.child .item-top{{grid-template-columns:100px 1fr;gap:14px}}dl{{grid-template-columns:1fr}}h2{{font-size:20px}}.evidence-grid{{grid-template-columns:1fr}}}}
</style></head><body><main><header><div class="eyebrow">购买记录 / 入库前资料</div><h1>从订单，整理到实物</h1>
<p>先看物品、选款和来源，再按需展开截图。套餐赠品随主商品归组；补贴、服务等记录单独保留。</p>
{('<p>' + esc(report['scope_note']) + '</p>') if report.get('scope_note') else ''}
<div class="stats"><span><b>{len(roots)}</b>{group_label}</span><span><b>{len(report['items'])}</b>{item_label}（含 {gifts} 项赠品）</span><span><b>{len(report['excluded_records'])}</b>项非实物已排除</span></div>
<nav><a href="items.json">实物结构化数据</a><a href="source-orders.json">来源订单数据</a><a href="report.json">完整整理结果</a></nav></header>
{''.join(groups)}<details class="excluded"><summary>已排除的非实物记录 · {len(report['excluded_records'])} 项</summary><ul>{excluded}</ul></details>
<footer>范围：{esc(scope_note)}订单数量不代表当前持有数量，尚未写入库存。<br>
{esc(image_note)}页面合计、优惠、权益面额和物品购入成本分别记录。</footer></main></body></html>'''


def build(details, review_file, out):
    details, out = Path(details).resolve(), Path(out).resolve()
    reviews = read_json(Path(review_file))
    report = normalize_purchases(jd_observations(details), reviews['orders'])
    validate_evidence(report, details)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    outputs = {'report.json': report, 'items.json': report['items'], 'source-orders.json': report['source_orders']}
    for name, value in outputs.items():
        target = out / name
        target.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        target.chmod(0o600)
    target = out / 'index.html'
    target.write_text(render_report(report, details, out), encoding='utf-8')
    target.chmod(0o600)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--details', required=True)
    parser.add_argument('--review', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    result = build(args.details, args.review, args.out)
    print(json.dumps({'source_orders': len(result['source_orders']), 'physical_items': len(result['items']),
                      'excluded': len(result['excluded_records']), 'report': str(Path(args.out) / 'index.html')}))
