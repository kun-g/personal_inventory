"""Draw a fictional scrolling order list and encode it as a video with a known answer.

  .venv/bin/python scripts/order_intake/synth_order_video.py OUT.mp4

Writes OUT.answer.json beside the video: the orders, their pixel boxes on the scrolling
canvas, and the scroll timeline. Nothing in the picture is a real purchase.
"""
import argparse
import json
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH = 720
HEIGHT = 1280
CHROME = 112
BOTTOM = 28
FPS = 30
SCROLL_SPEED = 220
HOLD_START = 0.6
HOLD_END = 0.7
GAP = 16
PAD = 18

PLATFORM_COLOR = {
    '淘宝': (255, 80, 0),
    '天猫': (255, 0, 54),
    '京东': (225, 37, 27),
    '拼多多': (224, 46, 36),
}
PAGE = (244, 245, 247)
CARD = (255, 255, 255)
INK = (32, 32, 32)
MUTED = (110, 114, 120)
PRICE = (225, 37, 27)
STATUS_COLOR = {
    '交易成功': (22, 140, 78),
    '已完成': (22, 140, 78),
    '待收货': (200, 120, 20),
    '已退款': (140, 140, 140),
    '充值成功': (20, 110, 180),
}

# Standard answer. Geometry is filled in when the canvas is drawn.
CATALOG = [
    {'platform': '淘宝', 'shop': '云栖文具店', 'title': '雾蓝中性笔 0.5mm', 'sku': '黑色 12支装',
     'quantity': 2, 'amount': '19.90', 'ordered_at': '2026-01-12', 'status': '交易成功'},
    {'platform': '京东', 'shop': '北桥数码', 'title': '便携蓝牙耳机 MiniBud', 'sku': '白色',
     'quantity': 1, 'amount': '89.00', 'ordered_at': '2026-02-03', 'status': '已完成'},
    {'platform': '拼多多', 'shop': '河灯家居', 'title': '棉麻收纳盒', 'sku': '大号 米白',
     'quantity': 1, 'amount': '23.50', 'ordered_at': '2026-02-18', 'status': '待收货', 'extra': 200},
    {'platform': '天猫', 'shop': '星澜会员店', 'title': '超级会员年卡', 'sku': '电子卡',
     'quantity': 1, 'amount': '88.00', 'ordered_at': '2026-03-01', 'status': '交易成功'},
    {'platform': '淘宝', 'shop': '南风充值', 'title': '手机话费充值 50元', 'sku': '移动',
     'quantity': 1, 'amount': '49.50', 'ordered_at': '2026-03-04', 'status': '充值成功'},
    {'platform': '京东', 'shop': '北桥数码', 'title': 'USB-C 数据线 1米', 'sku': '黑色',
     'quantity': 3, 'amount': '15.80', 'ordered_at': '2026-03-20', 'status': '已退款'},
    {'platform': '拼多多', 'shop': '山茶日用', 'title': '无香抽纸 24包', 'sku': '无香',
     'quantity': 1, 'amount': '32.00', 'ordered_at': '2026-04-02', 'status': '交易成功'},
    {'platform': '淘宝', 'shop': '南窗纸品', 'title': '横线笔记本 A5', 'sku': '80页 蓝色',
     'quantity': 4, 'amount': '26.00', 'ordered_at': '2026-04-15', 'status': '交易成功'},
]

FONT_CANDIDATES = (
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/System/Library/Fonts/STHeiti Medium.ttc',
    '/Library/Fonts/Arial Unicode.ttf',
    '/System/Library/Fonts/Supplemental/Arial Unicode.ttf',
)


def view_height():
    return HEIGHT - CHROME - BOTTOM


def load_fonts():
    path = next((candidate for candidate in FONT_CANDIDATES if Path(candidate).exists()), None)
    if path is None:
        raise SystemExit('找不到中文字体，无法生成合成订单录屏')
    return {
        'badge': ImageFont.truetype(path, 22),
        'shop': ImageFont.truetype(path, 28),
        'title': ImageFont.truetype(path, 32),
        'body': ImageFont.truetype(path, 26),
        'chrome': ImageFont.truetype(path, 34),
    }


def _text_height(font):
    box = font.getbbox('订单规格实付')
    return box[3] - box[1]


def paint_canvas(fonts, orders=None, show_badge=True):
    title_h = _text_height(fonts['title'])
    body_h = _text_height(fonts['body'])
    shop_h = _text_height(fonts['shop'])
    block = PAD + shop_h + 14 + title_h + 10 + body_h + 8 + body_h + 8 + body_h + PAD
    cards = []
    y = 12
    for order in (CATALOG if orders is None else orders):
        height = block + int(order.get('extra') or 0)
        cards.append({**{k: v for k, v in order.items() if k != 'extra'}, 'y0': y, 'y1': y + height})
        y += height + GAP
    canvas = Image.new('RGB', (WIDTH, y), PAGE)
    draw = ImageDraw.Draw(canvas)
    for card in cards:
        draw.rounded_rectangle([12, card['y0'], WIDTH - 12, card['y1']], radius=16, fill=CARD)
        x = 12 + PAD
        top = card['y0'] + PAD
        shop_x = x
        if show_badge:
            badge = card['platform']
            bb = fonts['badge'].getbbox(badge)
            bw, bh = bb[2] - bb[0] + 20, bb[3] - bb[1] + 12
            draw.rounded_rectangle([x, top, x + bw, top + bh], radius=8, fill=PLATFORM_COLOR[card['platform']])
            draw.text((x + 10, top + 4), badge, font=fonts['badge'], fill='white')
            shop_x = x + bw + 12
        draw.text((shop_x, top), card['shop'], font=fonts['shop'], fill=INK)
        status = card['status']
        sw = fonts['body'].getbbox(status)[2]
        draw.text((WIDTH - 12 - PAD - sw, top + 2), status, font=fonts['body'],
                  fill=STATUS_COLOR.get(status, MUTED))
        cursor = top + shop_h + 14
        draw.text((x, cursor), card['title'], font=fonts['title'], fill=INK)
        cursor += title_h + 10
        draw.text((x, cursor), f"规格 {card['sku']}", font=fonts['body'], fill=MUTED)
        cursor += body_h + 8
        draw.text((x, cursor), f"数量 {card['quantity']}", font=fonts['body'], fill=INK)
        amount = f"实付 ¥{card['amount']}"
        aw = fonts['body'].getbbox(amount)[2]
        draw.text((WIDTH - 12 - PAD - aw, cursor), amount, font=fonts['body'], fill=PRICE)
        cursor += body_h + 8
        draw.text((x, cursor), f"下单 {card['ordered_at']}", font=fonts['body'], fill=MUTED)
    return canvas, cards


def paint_chrome(fonts, platform=''):
    """platform set: the name lives in the header, not on each card."""
    image = Image.new('RGB', (WIDTH, CHROME), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    if platform:
        color = PLATFORM_COLOR[platform]
        draw.rectangle([0, 0, WIDTH, 10], fill=color)
        draw.text((WIDTH // 2, 40), platform, font=fonts['chrome'], fill=color, anchor='mm')
        draw.text((WIDTH // 2, 86), '我的订单', font=fonts['shop'], fill=INK, anchor='mm')
    else:
        draw.text((WIDTH // 2, 62), '我的订单', font=fonts['chrome'], fill=INK, anchor='mm')
    draw.line([(0, CHROME - 1), (WIDTH, CHROME - 1)], fill=(230, 230, 230))
    return image


def offset_at(t, spec):
    if t <= spec['hold_start']:
        return 0.0
    moved = (t - spec['hold_start']) * spec['scroll_speed']
    return float(min(spec['max_offset'], moved))


def compose(canvas, chrome, offset):
    frame = Image.new('RGB', (WIDTH, HEIGHT), PAGE)
    frame.paste(chrome, (0, 0))
    view_h = view_height()
    top = int(round(offset))
    crop = canvas.crop((0, top, WIDTH, top + view_h))
    frame.paste(crop, (0, CHROME))
    draw = ImageDraw.Draw(frame)
    draw.rectangle([0, HEIGHT - BOTTOM, WIDTH, HEIGHT], fill=(255, 255, 255))
    return frame


def timeline(canvas_height):
    max_offset = max(0, canvas_height - view_height())
    scroll_time = max_offset / SCROLL_SPEED if max_offset else 0
    duration = HOLD_START + scroll_time + HOLD_END
    return max_offset, duration


def build(out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fonts = load_fonts()
    canvas, cards = paint_canvas(fonts)
    chrome = paint_chrome(fonts)
    max_offset, duration = timeline(canvas.height)
    frames = int(round(duration * FPS)) + 1
    proc = subprocess.Popen(
        ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
         '-s', f'{WIDTH}x{HEIGHT}', '-r', str(FPS), '-i', '-',
         '-an', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '16', '-g', '10', str(out)],
        stdin=subprocess.PIPE)
    try:
        for i in range(frames):
            spec_offset = offset_at(i / FPS, {
                'hold_start': HOLD_START, 'scroll_speed': SCROLL_SPEED, 'max_offset': max_offset})
            proc.stdin.write(compose(canvas, chrome, spec_offset).tobytes())
    finally:
        proc.stdin.close()
        code = proc.wait()
    if code:
        raise SystemExit(f'合成视频编码失败：ffmpeg 退出码 {code}')
    spec = {
        'video': out.name,
        'width': WIDTH,
        'height': HEIGHT,
        'chrome': CHROME,
        'bottom': BOTTOM,
        'view_height': view_height(),
        'fps': FPS,
        'scroll_speed': SCROLL_SPEED,
        'hold_start': HOLD_START,
        'hold_end': HOLD_END,
        'max_offset': max_offset,
        'duration': round(duration, 3),
        'canvas_height': canvas.height,
        'orders': cards,
    }
    answer = out.with_suffix('.answer.json')
    answer.write_text(json.dumps(spec, ensure_ascii=False, indent=1))
    print(f'{out} {duration:.1f}s {len(cards)} orders')
    return spec


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('out')
    args = parser.parse_args()
    build(args.out)


if __name__ == '__main__':
    main()
