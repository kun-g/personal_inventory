"""Read-only comparison of extracted orders with the current inventory.

Run from the repo root, after extract.py:
  .venv/bin/python scripts/order_intake/match.py OUT_DIR

Connects with inventory_mcp.InventoryClient to this checkout's .inventory.env port.
Port 8765 is refused. Only GET /api/items is called; nothing is written.
"""
import argparse
import json
import sys
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from inventory.items.duplicates import THRESHOLD, normalized  # noqa: E402
from inventory_mcp import InventoryClient, configuration  # noqa: E402

# Orders whose title, spec or status contains one of these are not physical goods on hand.
NON_PHYSICAL_MARKERS = ('话费', '会员', '充值', '红包', '优惠券', '流量包')
REFUND_MARKERS = ('退款', '已取消', '交易关闭')
# Same placeholders the app stores when a name was left blank. They are not product names.
PLACEHOLDER_NAMES = ('待识别物品', '待确认物品')
NAME_MIN = 4
MATCH_LIMIT = 3

GROUP_ORDER = (
    ('in_inventory', '可能已入库'),
    ('missing', '库存里没有'),
    ('non_physical', '非实物或已退款'),
)


def refuse_production(url):
    if urlsplit(url).port == 8765:
        raise SystemExit('拒绝连接 8765：请在 .inventory.env 设置本 worktree 端口')


def non_physical(order):
    title = f"{order.get('title') or ''}{order.get('sku') or ''}"
    status = order.get('status') or ''
    if any(marker in status for marker in REFUND_MARKERS):
        return True
    blob = title + status
    return any(marker in blob for marker in NON_PHYSICAL_MARKERS)


def _reasons(order, item, score, contained):
    reasons = []
    if contained == 'name':
        reasons.append(f"订单标题或规格包含库存名称「{item['name']}」")
    elif contained == 'title':
        reasons.append(f"库存名称包含订单标题「{order['title']}」")
    else:
        reasons.append(f"订单标题与库存名称相似度 {score:.0%}")
    model = (item.get('model') or '').strip()
    hay = normalized(f"{order.get('title') or ''}{order.get('sku') or ''}")
    if model and len(normalized(model)) >= 2 and normalized(model) in hay:
        reasons.append(f"规格或标题包含型号「{model}」")
    return reasons


def rank_items(order, items, limit=MATCH_LIMIT):
    """Up to `limit` inventory rows that might be this purchase. Highest score first."""
    title = normalized(order.get('title') or '')
    hay = normalized(f"{order.get('title') or ''}{order.get('sku') or ''}")
    placeholders = {normalized(placeholder) for placeholder in PLACEHOLDER_NAMES}
    ranked = []
    for item in items:
        name = normalized(item.get('name') or '')
        if len(name) < NAME_MIN or name in placeholders:
            continue
        contained = ''
        score = 0
        if name in hay:
            contained, score = 'name', 0.95
        elif title and title in name:
            contained, score = 'title', 0.90
        elif title:
            score = SequenceMatcher(None, title, name).ratio()
        if score < THRESHOLD:
            continue
        ranked.append((score, str(item.get('id') or ''), {
            'id': item.get('id'),
            'name': item.get('name') or '',
            'model': item.get('model') or '',
            'score': round(score, 4),
            'reasons': _reasons(order, item, score, contained),
        }))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    return [row[2] for row in ranked[:limit]]


def match_orders(orders, items):
    grouped = {key: [] for key, _ in GROUP_ORDER}
    for order in orders:
        matches = rank_items(order, items)
        if non_physical(order):
            group = 'non_physical'
        elif matches:
            group = 'in_inventory'
        else:
            group = 'missing'
        grouped[group].append({**order, 'matches': matches})
    return grouped


def render_markdown(grouped):
    lines = ['# 订单与库存比对', '', '只读查询库存，未写入、未改表。', '']
    for key, title in GROUP_ORDER:
        rows = grouped[key]
        lines.append(f'## {title}')
        lines.append('')
        if not rows:
            lines.append('（无）')
            lines.append('')
            continue
        for n, order in enumerate(rows, 1):
            qty = '' if order.get('quantity') is None else f" × {order['quantity']}"
            lines.append(f"### {n}. {order.get('title') or '未命名订单'}")
            lines.append(f"- 平台：{order.get('platform') or '未知'} / {order.get('shop') or '未知店铺'}")
            lines.append(f"- 规格：{order.get('sku') or '无'}{qty}")
            lines.append(f"- 实付：{order.get('amount') or '未知'}")
            lines.append(f"- 时间：{order.get('ordered_at') or '列表未显示'}")
            lines.append(f"- 状态：{order.get('status') or '未知'}")
            frames = '、'.join(str(frame) for frame in order.get('frames') or [])
            lines.append(f"- 来源帧：{frames or '未知'}")
            if order['matches']:
                lines.append('- 可能对应：')
                for m, item in enumerate(order['matches'], 1):
                    model = f"，型号 {item['model']}" if item.get('model') else ''
                    why = '；'.join(item['reasons'])
                    lines.append(f"  {m}. {item['name']}{model}（{item['id']}）— {why}")
            else:
                lines.append('- 可能对应：无')
            lines.append('')
    return '\n'.join(lines)


def load_items(client):
    items = client.json('GET', '/api/items')
    if not isinstance(items, list):
        raise SystemExit('库存物品列表格式无法识别')
    return items


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('out')
    args = parser.parse_args()
    out = Path(args.out)
    orders_path = out / 'orders.json'
    if not orders_path.exists():
        raise SystemExit(f'缺少 {orders_path}，请先运行 extract.py')
    orders = json.loads(orders_path.read_text())['orders']
    url, data = configuration(ROOT)
    refuse_production(url)
    client = InventoryClient(url, data)
    try:
        items = load_items(client)
    finally:
        client.close()
    grouped = match_orders(orders, items)
    (out / 'matches.md').write_text(render_markdown(grouped))
    (out / 'matches.json').write_text(json.dumps(
        {'url': url, 'groups': grouped}, ensure_ascii=False, indent=1))
    for key, title in GROUP_ORDER:
        print(f'{title} {len(grouped[key])}')


if __name__ == '__main__':
    main()
