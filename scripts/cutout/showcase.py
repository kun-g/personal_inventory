"""Render a cut-out subject (RGBA PNG) into square showcase images.

Only global tone adjustments (exposure / white balance) and compositing are
applied; the subject's pixels are never regenerated.
"""
import argparse
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

SIZE = 1024


def correct(subject, strength=0.6):
    """Mild white balance and exposure, measured on opaque pixels only.

    White balance uses near-neutral pixels (low saturation, not dark) so that
    a red case or a black device is not "corrected" toward gray.
    """
    rgb, alpha = subject.convert('RGB'), subject.getchannel('A')
    mask = alpha.point(lambda a: 255 if a > 200 else 0)
    if not mask.getbbox():
        return subject, {'gains': [1, 1, 1], 'exposure': 1, 'neutral': 0}
    _, sat, val = rgb.convert('HSV').split()
    neutral = ImageChops.multiply(ImageChops.multiply(mask, sat.point(lambda v: 255 if v < 40 else 0)),
                                  val.point(lambda v: 255 if v > 70 else 0))
    opaque, neutral_count = mask.histogram()[255], neutral.histogram()[255]
    share = neutral_count / max(opaque, 1)
    gains = [1.0, 1.0, 1.0]
    if share > 0.03:
        means = ImageStat.Stat(rgb, neutral).mean
        gray = sum(means) / 3
        gains = [min(max(1 + strength * (gray / max(m, 1) - 1), 0.94), 1.06) for m in means]
    # Exposure: nudge median luminance toward mid-gray; brighten up to 20%, darken at most 5%
    # (light-colored objects are legitimately bright).
    hist = rgb.convert('L').histogram(mask)
    total, acc, median = sum(hist), 0, 128
    for level, count in enumerate(hist):
        acc += count
        if acc >= total / 2:
            median = level
            break
    exposure = min(max((128 / max(median, 1)) ** 0.5, 0.95), 1.2)
    luts = []
    for gain in gains:
        g = gain * exposure
        luts += [min(255, round(i * g)) for i in range(256)]
    out = rgb.point(luts)
    out.putalpha(alpha)
    return out, {'gains': [round(g, 3) for g in gains], 'exposure': round(exposure, 3), 'neutral': round(share, 3)}


def fit(subject, margin):
    box = round(SIZE * (1 - 2 * margin))
    bbox = subject.getchannel('A').point(lambda a: 255 if a > 8 else 0).getbbox()
    subject = subject.crop(bbox) if bbox else subject
    scale = box / max(subject.size)
    return subject.resize((max(1, round(subject.width * scale)), max(1, round(subject.height * scale))), Image.LANCZOS)


def vertical_gradient(top, bottom):
    strip = Image.new('RGB', (1, 256))
    for y in range(256):
        t = y / 255
        strip.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return strip.resize((SIZE, SIZE), Image.BICUBIC)


def radial_gradient(center, edge):
    mask = Image.radial_gradient('L').resize((SIZE, SIZE), Image.BICUBIC)  # 0 center → 255 edge
    return Image.composite(Image.new('RGB', (SIZE, SIZE), edge), Image.new('RGB', (SIZE, SIZE), center), mask)


def drop_shadow(alpha, opacity, blur, offset):
    shadow = Image.new('L', (SIZE, SIZE), 0)
    shadow.paste(alpha.point(lambda a: round(a * opacity)), offset)
    return shadow.filter(ImageFilter.GaussianBlur(blur))


def contact_shadow(x, y, width, opacity):
    shadow = Image.new('L', (SIZE, SIZE), 0)
    h = max(10, width // 9)
    ImageDraw.Draw(shadow).ellipse((x + width * 0.08, y - h / 2, x + width * 0.92, y + h / 2), fill=round(255 * opacity))
    return shadow.filter(ImageFilter.GaussianBlur(h * 0.6))


def compose(subject, background, shadow_color, shadows):
    canvas = background.copy()
    for layer in shadows:
        canvas = Image.composite(Image.new('RGB', (SIZE, SIZE), shadow_color), canvas, layer)
    canvas.paste(subject, (0, 0), subject)
    return canvas


def place(subject, margin, lift=0.0):
    fitted = fit(subject, margin)
    x = (SIZE - fitted.width) // 2
    y = (SIZE - fitted.height) // 2 - round(SIZE * lift)
    layer = Image.new('RGBA', (SIZE, SIZE), (0, 0, 0, 0))
    layer.paste(fitted, (x, y))
    return layer, x, y, fitted


def style_studio(subject):
    """Light gray radial "seamless paper", contact shadow + faint drop shadow."""
    layer, x, y, fitted = place(subject, 0.12, lift=0.02)
    alpha = layer.getchannel('A')
    return compose(layer, radial_gradient((252, 252, 252), (226, 228, 232)), (60, 64, 72), [
        drop_shadow(alpha, 0.18, 22, (0, 14)),
        contact_shadow(x, y + fitted.height, fitted.width, 0.30)])


def style_warm(subject):
    """Flat warm off-white, soft directional shadow down-right."""
    layer, *_ = place(subject, 0.13)
    return compose(layer, Image.new('RGB', (SIZE, SIZE), (245, 241, 233)), (92, 76, 58), [
        drop_shadow(layer.getchannel('A'), 0.28, 28, (16, 24))])


def style_sage(subject):
    """Vertical gradient in the app's sage palette, floating with a soft halo shadow."""
    layer, *_ = place(subject, 0.14)
    return compose(layer, vertical_gradient((240, 244, 234), (214, 225, 206)), (33, 79, 60), [
        drop_shadow(layer.getchannel('A'), 0.22, 36, (0, 30))])


STYLES = {'studio': style_studio, 'warm': style_warm, 'sage': style_sage}


def render_all(subject_path, out_dir, styles=STYLES):
    subject = Image.open(subject_path).convert('RGBA')
    corrected, info = correct(subject)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, style in styles.items():
        path = out_dir / f'showcase-{name}.jpg'
        style(corrected).save(path, 'JPEG', quality=90)
        paths[name] = path
    return paths, info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('subject', type=Path, help='RGBA PNG from cutout')
    parser.add_argument('out_dir', type=Path)
    args = parser.parse_args()
    paths, info = render_all(args.subject, args.out_dir)
    print(info)
    for path in paths.values():
        print(path)


if __name__ == '__main__':
    main()
