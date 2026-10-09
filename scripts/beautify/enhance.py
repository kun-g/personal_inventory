"""Issue #18 route B+: stronger, still faithful showcase rendering on top of #8's Vision cutout.

Compared with scripts/cutout/showcase.py (`studio`), this adds:
- edge cleanup: shrink the alpha by ~1px and feather it, removing the background fringe;
- tone: per-subject auto levels (0.5% clip, measured on opaque pixels only), a gentle S-curve,
  +10% saturation and an unsharp mask for "clarity";
- light: a soft key-light gradient across the subject (top-left brighter, bottom-right darker);
- framing: tighter margin (8%) and a slightly stronger, layered shadow;
- output: a trimmed transparent WebP (`cutout.webp`) is the primary artifact; the UI composes the
  background with CSS. The baked JPEG templates are kept for comparison:
- templates: `plus` (light seamless paper) and `stage` (charcoal stage with a floor reflection,
  meant for colorful PCBs / dark gear).

Every operation is global or geometric; no pixel of the subject is regenerated.
"""
import argparse
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'cutout'))
import showcase  # noqa: E402

SIZE = showcase.SIZE


def clean_edges(subject):
    alpha = subject.getchannel('A')
    alpha = alpha.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.8))
    out = subject.copy()
    out.putalpha(alpha)
    return out


def levels(subject, clip=0.005):
    """Auto levels per channel-luminance, measured on opaque pixels so the background never counts."""
    rgb, alpha = subject.convert('RGB'), subject.getchannel('A')
    mask = alpha.point(lambda a: 255 if a > 200 else 0)
    hist = rgb.convert('L').histogram(mask)
    total = sum(hist)
    if not total:
        return subject
    lo_acc = hi_acc = 0
    lo, hi = 0, 255
    for level in range(256):
        lo_acc += hist[level]
        if lo_acc > total * clip:
            lo = level
            break
    for level in range(255, -1, -1):
        hi_acc += hist[level]
        if hi_acc > total * clip:
            hi = level
            break
    # Don't over-stretch: keep at least a 150-level span and never crush a mostly-dark object.
    lo, hi = min(lo, 40), max(hi, lo + 150, 215)
    lut = []
    for i in range(256):
        t = min(max((i - lo) / max(hi - lo, 1), 0), 1)
        s = t + 0.12 * t * (1 - t) * (2 * t - 1) * 2  # gentle S-curve around mid-gray
        lut.append(round(min(max(s, 0), 1) * 255))
    out = rgb.point(lut * 3)
    out.putalpha(alpha)
    return out


def key_light(subject, strength=0.07):
    """Multiply by a diagonal light map: +strength at top-left, -strength at bottom-right."""
    w, h = subject.size
    small = Image.new('L', (64, 64))
    small.putdata([round(255 * (x + y) / 126) for y in range(64) for x in range(64)])
    ramp = small.resize((w, h), Image.BILINEAR)  # 0 = top-left (bright) → 255 = bottom-right (dark)
    rgb, alpha = subject.convert('RGB'), subject.getchannel('A')
    gain = ramp.point(lambda v: round(255 * (1 + strength - 2 * strength * v / 255) / (1 + strength)))
    lit = ImageChops.multiply(rgb, Image.merge('RGB', [gain] * 3))
    lit = ImageEnhance.Brightness(lit).enhance(1 + strength)
    lit.putalpha(alpha)
    return lit


def polish(subject):
    subject, info = showcase.correct(clean_edges(subject))
    subject = levels(subject)
    alpha = subject.getchannel('A')
    rgb = ImageEnhance.Color(subject.convert('RGB')).enhance(1.10)
    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=3))
    rgb.putalpha(alpha)
    return key_light(rgb), info


def style_plus(subject):
    layer, x, y, fitted = showcase.place(subject, 0.08, lift=0.025)
    alpha = layer.getchannel('A')
    bg = showcase.radial_gradient((255, 255, 255), (218, 221, 226))
    return showcase.compose(layer, bg, (48, 52, 60), [
        showcase.drop_shadow(alpha, 0.22, 30, (0, 22)),
        showcase.drop_shadow(alpha, 0.20, 6, (0, 5)),
        showcase.contact_shadow(x, y + fitted.height, fitted.width, 0.38)])


def style_stage(subject):
    layer, x, y, fitted = showcase.place(subject, 0.10, lift=0.07)
    alpha = layer.getchannel('A')
    bg = showcase.radial_gradient((70, 74, 82), (24, 26, 30))
    canvas = showcase.compose(layer, bg, (0, 0, 0), [
        showcase.drop_shadow(alpha, 0.55, 26, (0, 18)),
        showcase.contact_shadow(x, y + fitted.height, fitted.width, 0.6)])
    # Floor reflection: flipped subject, fading out over 22% of the canvas height.
    floor = y + fitted.height
    room = SIZE - floor
    if room > 8:
        mirror = ImageOps.flip(fitted).crop((0, 0, fitted.width, min(fitted.height, room)))
        span = SIZE * 0.22
        column = Image.new('L', (1, mirror.height))
        for row in range(mirror.height):
            column.putpixel((0, row), round(max(0.0, 70 * (1 - row / span))))
        fade = ImageChops.multiply(column.resize(mirror.size), mirror.getchannel('A'))
        canvas.paste(mirror.convert('RGB'), (x, floor + 2), fade)
    return canvas


STYLES = {'plus': style_plus, 'stage': style_stage}


def save_cutout(subject, path, max_side=1024):
    """Primary B artifact (#8 decision): transparent WebP trimmed to the subject; the UI draws the background."""
    bbox = subject.getchannel('A').point(lambda a: 255 if a > 8 else 0).getbbox()
    subject = subject.crop(bbox) if bbox else subject
    subject.thumbnail((max_side, max_side), Image.LANCZOS)
    subject.save(path, 'WEBP', quality=85, alpha_quality=90, method=6)
    return path


def render_styles(polished, out_dir):
    paths = {}
    for name, style in STYLES.items():
        path = out_dir / f'b-{name}.jpg'
        style(polished).save(path, 'JPEG', quality=90)
        paths[name] = path
    return paths


def render(subject_path, out_dir):
    polished, info = polish(Image.open(subject_path).convert('RGBA'))
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = render_styles(polished, out_dir)
    paths['cutout'] = save_cutout(polished, out_dir / 'cutout.webp')
    return paths, info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('subject', type=Path, help='RGBA PNG from scripts/cutout/cutout.swift')
    parser.add_argument('out_dir', type=Path)
    args = parser.parse_args()
    paths, info = render(args.subject, args.out_dir)
    print(info)
    for path in paths.values():
        print(path)


if __name__ == '__main__':
    main()
