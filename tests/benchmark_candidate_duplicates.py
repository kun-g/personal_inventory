"""Reproducible local benchmark: 1000 items × 8 real-size synthetic JPEG previews.

No cloud calls or real inventory; temporary files/database are removed afterwards.
Run: .venv/bin/python tests/benchmark_candidate_duplicates.py
"""
import hashlib
import io
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import time

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from inventory.items import duplicates
from inventory.items.merging import plan


def main():
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        # Same dimensions/quality as render_preview. Distinct noisy/textured
        # images exercise JPEG decoding and fingerprint computation, not flat-image exits.
        rng = random.Random(17)
        previews = []
        for seed in range(16):
            image = Image.effect_noise((1600, 1200), 45).convert('RGB')
            draw = ImageDraw.Draw(image)
            for _ in range(80):
                x, y = rng.randrange(1400), rng.randrange(1000)
                draw.rectangle((x, y, x+200, y+200), fill=tuple(rng.randrange(256) for _ in range(3)))
            out = io.BytesIO(); image.save(out, 'JPEG', quality=86)
            previews.append(out.getvalue())
        photos = []
        for index in range(8001):
            # Trailing bytes make distinct file identities without expensive image generation.
            content = previews[index % len(previews)] + str(index).encode()
            photo = hashlib.sha256(content).hexdigest() + '.preview.jpg'
            (directory / photo).write_bytes(content)
            photos.append(photo)
        conn = sqlite3.connect(':memory:'); conn.row_factory = sqlite3.Row
        conn.executescript('''CREATE TABLE items(id TEXT, name TEXT, model TEXT, category TEXT, photos TEXT,
          condition TEXT, location_id TEXT, quantity REAL, precision TEXT, unit TEXT, identity TEXT,
          notes TEXT, version INTEGER, created_at TEXT, updated_at TEXT);
          CREATE TABLE item_attributes(item_id TEXT, document TEXT, version INTEGER);''')
        for index in range(1000):
            conn.execute('INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (str(index), '合成温度传感器模块', 'MODEL-17', '', json.dumps(photos[index*8:index*8+8]),
                          'usable', 'location', 10, 'exact', '件', 'confirmed', '', 1, 'now', 'now'))
        candidate = dict(name='合成温度传感器模块', model='MODEL-17', category='', photos=[photos[-1]],
                         location_id='location', quantity=2, precision='exact', unit='件')
        def measure(label, action):
            before = duplicates._fingerprint.cache_info()
            start = time.perf_counter(); result = action(); elapsed = time.perf_counter()-start
            after = duplicates._fingerprint.cache_info()
            print(json.dumps({'case': label, 'seconds': round(elapsed, 4), 'fingerprint_misses': after.misses-before.misses,
                              'fingerprint_hits': after.hits-before.hits, 'results': len(result)}, ensure_ascii=False), flush=True)
        duplicates._fingerprint.cache_clear()
        measure('weak text / cold / 1000 items', lambda: duplicates.matches(conn, {**candidate, 'name':'abcdef', 'model':'zzzzzz'}, directory))
        measure('all text identical / cold / 8001 previews', lambda: duplicates.matches(conn, candidate, directory))
        measure('all text identical / warm / 8001 previews', lambda: duplicates.matches(conn, candidate, directory))
        measure('one target plan / warm', lambda: plan(conn, candidate, '0', directory))
        duplicates._fingerprint.cache_clear()
        measure('one target plan / cold', lambda: plan(conn, candidate, '0', directory))
        print(json.dumps({'dimensions':'1600x1200', 'jpeg_quality':86, 'items':1000, 'previews':len(photos),
                          'bytes':sum(p.stat().st_size for p in directory.iterdir())}), flush=True)


if __name__ == '__main__':
    main()
