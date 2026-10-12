"""Build a private, resumable JD web intake report from captured evidence."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlparse
from urllib.request import urlopen

from .jd_web import write_private
from .purchases import normalize_purchases
from .purchase_report import render_report, validate_evidence


def product_sku(product):
    if product.get('sku'):
        return str(product['sku'])
    parsed = urlparse(product.get('product_url') or '')
    match = re.fullmatch(r'/(\d+)\.html', parsed.path)
    return match[1] if parsed.hostname == 'item.jd.com' and match else None


def preview_urls(product, list_products):
    """Use SKU identity across list/detail titles, never a different variant."""
    sku = product_sku(product)
    matched = [p for p in list_products if
               (sku and product_sku(p) == sku) or
               (not sku and not product_sku(p) and p.get('title') == product.get('title'))]
    return list(dict.fromkeys(p['image_url'] for p in [*matched, product] if p.get('image_url')))


def download_preview(url, root, allow_download=True):
    """Copy an observed public JD CDN image unchanged; never derive image URLs."""
    host = urlparse(url or '').hostname or ''
    if not host.endswith('.360buyimg.com'):
        return None
    name = 'web/images/' + hashlib.sha256(url.encode()).hexdigest()[:24] + '.jpg'
    path = root / name
    try:
        if not path.exists():
            if not allow_download or (root/'web/STOP').exists():
                return None
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with urlopen(url, timeout=12) as response:
                if not (urlparse(response.url).hostname or '').endswith('.360buyimg.com'):
                    return None
                data = response.read(10_000_001)
            if len(data) > 10_000_000:
                return None
            path.write_bytes(data)
            path.chmod(0o600)
        from PIL import Image
        with Image.open(path) as image:
            width, height = image.size
            image.verify()
    except Exception:
        return None
    return {'type': 'image', 'file': name, 'label': '订单关联商品完整图片',
            'source_url': url, 'image_width': width, 'image_height': height,
            'low_resolution': min(width, height) < 360}


def build(root, download_images=False):
    root = Path(root).resolve()
    web = root / 'web'
    index = json.loads((web / 'list-index.json').read_text())
    image_cards = {}
    for path in sorted((web / 'list-images').glob('*.json')):
        if not path.name.endswith('.snapshot.json'):
            image_cards.update({c['order_number']: c for c in json.loads(path.read_text())['cards']})
    sources, reviews = [], {}
    manual_path = root / 'details/reviewed/decisions.json'
    manual = json.loads(manual_path.read_text())['orders'] if manual_path.exists() else {}
    for number, card in index['orders'].items():
        obs_path = web / f'observations/{number}.json'
        source_id = 'jd:' + number
        if obs_path.exists():
            source = json.loads(obs_path.read_text())
            source['evidence_files'] = ['web/' + p for p in source['evidence_files']]
            source['payment']['evidence_file'] = 'web/' + source['payment']['evidence_file']
            products = source['products']
            notes = ['网页自动提取，当前持有情况待核对。']
        else:
            source = {'platform':'jd','platform_name':'京东','order_number':number,
                      'ordered_at':card['placed_at'],'status':card['status'],
                      'title':'；'.join(p['title'] for p in card['products']),
                      'shop':None if card['merchant_label']=='京东' else card['merchant_label'],
                      'money':{},'payment':None,'evidence_files':['web/'+card['list_evidence']]}
            products = card['products']
            notes = ['只有列表记录，详情尚未采到；物品和付款构成待核对。']
        source['capture_status'] = 'detail' if obs_path.exists() else 'list_only'
        rows = []
        for i, product in enumerate(products):
            title = product.get('title') or source['title']
            sku = product_sku(product)
            variant = product.get('variant')
            gift = '赠品' in product.get('cells', [])
            row = {'key':f'sku-{sku or i}-{i}','name':title,'selected_variant':variant,
                   'ordered_quantity':int(product['quantity']) if str(product.get('quantity','')).isdigit() and int(product['quantity'])>0 else None,
                   'unit':'件','notes':list(notes),'properties':{'商品编号':sku} if sku else {},
                   'evidence':[{'type':'text','file':source['evidence_files'][0],'label':'订单网页文字证据'}],
                   'acquisition':{'kind':'gift' if gift else 'unknown'}}
            if gift:
                row['acquisition']['basis']=[{'type':'source','detail':'订单商品价格栏明确标为赠品'}]
                row['notes'].append('订单明确标为赠品，所属主商品尚待核对。')
            param_path = web / f'products/{sku}.json'
            if sku and param_path.exists():
                parameters = json.loads(param_path.read_text())
                values = {r['label']:r['value'] for r in parameters.get('parameters',[]) if r.get('label') and r.get('value')}
                if values.get('商品编号') == sku:
                    row['brand'],row['model'] = values.get('品牌'),values.get('型号')
                    row['properties'].update({k:v for k,v in values.items() if k not in ('品牌','型号')})
                    row['notes'].append('品牌与型号补自当前同 SKU 商品参数页，订单选款保持原文。')
                    parameter_file=f'web/products/{sku}.json'
                    source['evidence_files'].append(parameter_file)
                    row['field_evidence']={'brand':{'file':parameter_file},'model':{'file':parameter_file}}
                    if not source.get('shop') and parameters.get('shop'):
                        source['shop']=parameters['shop']
                        source['shop_evidence']='current_product_page'
                        row['notes'].append('店铺名称来自当前同 SKU 商品页，历史店铺名未单独显示。')
            if download_images or (web / 'images').exists():
                previews = []
                for url in preview_urls(product, image_cards.get(number, card)['products']):
                    preview = download_preview(url, root, allow_download=download_images)
                    if preview:
                        previews.append(preview)
                        if not preview['low_resolution']:
                            break
                if previews:
                    row['preview'] = max(previews, key=lambda p: min(p['image_width'], p['image_height']))
                    source['evidence_files'].append(row['preview']['file'])
            rows.append(row)
        review = {'items':rows}
        # Exact dedicated service titles only. A promotion in a physical title
        # must not by itself exclude the physical purchase.
        service = bool(products) and all(re.search(r'^(?:京东[\-－].*手机回购补贴|冰洗\d+年只换不修|不满意包退$|京东.*安装[（(])',p.get('title','')) for p in products)
        if service:
            review.update(record_kind='nonphysical',nonphysical_kind='service_or_entitlement',
                          exclusion_reason='明确的安装、保障服务或回购补贴权益，没有新增实物。',
                          basis=[{'type':'source','file':source['evidence_files'][0]}])
        if source_id in manual:
            review = deepcopy(manual[source_id])
            for row in review.get('items',[]):
                for evidence in row.get('evidence',[]) + ([row['preview']] if row.get('preview') else []):
                    evidence['file'] = 'details/run-01/' + evidence['file']
                    source['evidence_files'].append(evidence['file'])
                # Add only directly observed same-SKU parameters to reviewed items.
                if len(products)==1 and products[0].get('sku'):
                    p=web/f'products/{products[0]["sku"]}.json'
                    if p.exists():
                        values={r['label']:r['value'] for r in json.loads(p.read_text()).get('parameters',[]) if r.get('label') and r.get('value')}
                        if values.get('商品编号')==products[0]['sku'] and not row.get('model'):
                            row['model']=values.get('型号')
                            row.setdefault('notes',[]).append('型号补自当前同 SKU 商品参数页。')
                            parameter_file=f'web/products/{products[0]["sku"]}.json'
                            source['evidence_files'].append(parameter_file)
                            row.setdefault('field_evidence',{})['model']={'file':parameter_file}
        source['title'] = source['title'] or '商品名称待补'
        sources.append(source)
        reviews[source_id] = review
    report = normalize_purchases(sources,reviews)
    for source in report['source_orders']:
        source['reviewed']=source['id'] in manual
    for item in report['items']:
        item['reviewed']=item['source_order_id'] in manual
    captured=sum(s['capture_status']=='detail' for s in report['source_orders'])
    report['coverage'].update(list_complete=index['all_periods_complete'],detail_count=captured,
                              list_only_count=len(sources)-captured)
    report['scope_note']=f'网页列表已收集 {len(sources)} 笔，其中 {captured} 笔已打开详情；5 笔已与镜像对照，其余为待核对资料。'
    runner_path = web / 'runner.json'
    if runner_path.exists():
        status_label = json.loads(runner_path.read_text()).get('status_label')
        if status_label:
            report['scope_note'] += ' ' + status_label + '。'
    report['image_note']='配图按商品编号匹配订单中的完整商品图；点击可看原图。低清来源按小尺寸显示并标记，原先 5 单保留已复核配图。网页文字原始证据单独保存。'
    validate_evidence(report,root)
    out=web/'report';out.mkdir(exist_ok=True,mode=0o700)
    for name,value in [('report',report),('source-orders',report['source_orders']),('items',report['items'])]:
        write_private(out/f'{name}.json',value)
    (out/'index.html').write_text(render_report(report,root,out))
    (out/'index.html').chmod(0o600)
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',required=True)
    p.add_argument('--download-images',action='store_true')
    a=p.parse_args();r=build(a.root,a.download_images)
    print(json.dumps(r['coverage'],ensure_ascii=False))
