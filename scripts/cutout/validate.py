"""Issue #8 phase 1: run Vision cutout + showcase styles over a photo folder and build a gallery.

Usage: .venv/bin/python scripts/cutout/validate.py [--photos data/photos] [--out artifacts/cutout]
Reads photos only; everything is written under --out (Git-ignored).
"""
import argparse
import html
import json
import subprocess
import time
from pathlib import Path

from PIL import Image

import showcase

HERE = Path(__file__).resolve().parent
THUMB = 360


def build_tool(out):
    binary = out / 'cutout-bin'
    source = HERE / 'cutout.swift'
    if not binary.exists() or binary.stat().st_mtime < source.stat().st_mtime:
        subprocess.run(['swiftc', '-O', str(source), '-o', str(binary)], check=True)
    return binary


def originals(folder):
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in ('.jpg', '.jpeg', '.png', '.heic', '.webp') and '.preview.' not in path.name:
            yield path


def cutout(binary, image, out_dir):
    start = time.perf_counter()
    proc = subprocess.run([str(binary), str(image), str(out_dir)], capture_output=True, text=True)
    elapsed = (time.perf_counter() - start) * 1000
    if proc.returncode:
        return {'error': proc.stderr.strip(), 'wall_ms': round(elapsed), 'instance_count': 0, 'instances': []}
    result = json.loads(proc.stdout)
    result['wall_ms'] = round(elapsed)
    return result


def thumb(src, dest, size=THUMB):
    with Image.open(src) as img:
        img = img.convert('RGBA' if dest.suffix == '.png' else 'RGB')
        img.thumbnail((size, size), Image.LANCZOS)
        img.save(dest)
    return dest


def process(binary, photo, photos_dir, out):
    key = photo.name.split('.')[0][:12]
    work = out / key
    work.mkdir(parents=True, exist_ok=True)
    preview = photos_dir / (photo.name.split('.')[0] + '.preview.jpg')
    row = {'key': key, 'original': photo.name, 'preview': preview.name if preview.exists() else None}
    # Full-resolution original is the run that is judged; the preview run measures the cheaper path.
    row['vision'] = cutout(binary, photo, work / 'full')
    if preview.exists():
        row['vision_preview'] = cutout(binary, preview, work / 'preview')
    thumb(preview if preview.exists() else photo, work / 'original-thumb.jpg', 480)
    subject = work / 'full' / 'subject.png'
    if subject.exists():
        start = time.perf_counter()
        styles, info = showcase.render_all(subject, work)
        row['showcase_ms'] = round((time.perf_counter() - start) * 1000)
        row['correction'] = info
        row['styles'] = {name: str(path.relative_to(out)) for name, path in styles.items()}
        row['subject_thumb'] = str(thumb(subject, work / 'subject-thumb.png', 480).relative_to(out))
        row['instance_thumbs'] = [str(thumb(work / 'full' / i['file'], work / f"thumb-{i['file']}", 200).relative_to(out))
                                  for i in row['vision']['instances']]
    return row


CSS = '''
body{font:14px -apple-system,sans-serif;margin:24px;background:#fafaf7;color:#222}
table{border-collapse:collapse}td,th{border-bottom:1px solid #ddd;padding:8px;vertical-align:top;text-align:left}
img{max-width:260px;max-height:260px;display:block}
.checker{background:conic-gradient(#ddd 25%,#fff 0 50%,#ddd 0 75%,#fff 0) 0 0/16px 16px}
.inst img{max-width:90px;max-height:90px;display:inline-block;margin:2px}
.meta{font-size:12px;color:#555;white-space:nowrap}.err{color:#b00}
'''


def gallery(rows, out):
    style_names = list(showcase.STYLES)
    head = ''.join(f'<th>{n}</th>' for n in ['原图', '抠图（合并）', *style_names, '信息'])
    body = []
    for r in rows:
        v = r['vision']
        cells = [f'<td><a href="{r["key"]}/original-thumb.jpg"><img src="{r["key"]}/original-thumb.jpg"></a>'
                 f'<div class="meta">{html.escape(r["original"][:12])}</div></td>']
        if 'subject_thumb' in r:
            inst = ''.join(f'<img class="checker" src="{t}">' for t in r['instance_thumbs'])
            cells.append(f'<td><img class="checker" src="{r["subject_thumb"]}"><div class="inst">{inst}</div></td>')
            cells += [f'<td><a href="{r["styles"][n]}"><img src="{r["styles"][n]}"></a></td>' for n in style_names]
        else:
            cells.append(f'<td colspan="{1 + len(style_names)}" class="err">未检出前景 {html.escape(v.get("error", ""))}</td>')
        pv = r.get('vision_preview', {})
        cells.append(f'<td class="meta">实例数：<b>{v["instance_count"]}</b><br>'
                     f'原图耗时：{v["wall_ms"]} ms（Vision {v.get("vision_ms", "-")} ms）<br>'
                     f'预览图耗时：{pv.get("wall_ms", "-")} ms（实例 {pv.get("instance_count", "-")}）<br>'
                     f'展示图 3 种：{r.get("showcase_ms", "-")} ms<br>'
                     f'校正：{html.escape(json.dumps(r.get("correction", {})))}</td>')
        body.append('<tr>' + ''.join(cells) + '</tr>')
    page = (f'<!doctype html><meta charset="utf-8"><title>抠图验证画廊</title><style>{CSS}</style>'
            f'<h1>Issue #8 抠图验证（{len(rows)} 张）</h1><table><tr>{head}</tr>{"".join(body)}</table>')
    (out / 'index.html').write_text(page, encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--photos', type=Path, default=Path('data/photos'))
    parser.add_argument('--out', type=Path, default=Path('artifacts/cutout'))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    binary = build_tool(args.out)
    rows = []
    for photo in originals(args.photos):
        rows.append(process(binary, photo, args.photos, args.out))
        v = rows[-1]['vision']
        print(f"{photo.name[:12]} instances={v['instance_count']} {v['wall_ms']}ms", flush=True)
    (args.out / 'results.json').write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    gallery(rows, args.out)
    print(args.out / 'index.html')


if __name__ == '__main__':
    main()
