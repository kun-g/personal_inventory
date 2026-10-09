"""Local, explainable candidate matching; no model/network or writes."""
import json
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

from PIL import Image, ImageOps, ImageStat

from attributes import schema_for

THRESHOLD = 0.72
WEIGHTS = {'name': 0.4, 'model': 0.35, 'photo': 0.25}


def normalized(value):
    return re.sub(r'[^\w]', '', unicodedata.normalize('NFKC', value or '').casefold())


def unique_identity(category, document):
    # ISBN identifies an edition, not one physical copy. Only masked identity
    # parameters (currently serials) identify an individual owned object.
    specs = (schema_for(category) or {}).get('parameters', {})
    return {key: fact['value'].strip() for key, fact in document.get('parameters', {}).items()
            if specs.get(key, {}).get('identity') and specs[key].get('mask')
            and fact.get('value', '').strip() and '•' not in fact['value']}


@lru_cache(maxsize=4096)
def _fingerprint(path, modified, size):
    try:
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert('RGB')
            gray = image.convert('L').resize((9, 8), Image.Resampling.LANCZOS)
            if ImageStat.Stat(gray).stddev[0] < 5:
                return None  # Flat backgrounds are not evidence of identity.
            pixels = list(gray.tobytes())
            bits = sum((pixels[y * 9 + x] > pixels[y * 9 + x + 1]) << (y * 8 + x)
                       for y in range(8) for x in range(8))
            return bits, ImageStat.Stat(image.resize((16, 16))).mean
    except (OSError, ValueError):
        return None


def fingerprint(directory, photo):
    # Stored photo IDs still cross a filesystem boundary; accept IDs only.
    if directory is None or not re.fullmatch(r'[0-9a-f]{64}\.preview\.jpg', photo):
        return None
    path = directory / photo
    try:
        stat = path.stat()
    except OSError:
        return None
    return _fingerprint(str(path), stat.st_mtime_ns, stat.st_size)


def photo_similarity(left, right, directory):
    if set(left) & set(right):
        return 1.0
    lhs = [fp for p in left if (fp := fingerprint(directory, p)) is not None]
    rhs = [fp for p in right if (fp := fingerprint(directory, p)) is not None]
    if not lhs or not rhs:
        return None
    # Random dHashes often agree on half their bits; do not count that as 50% evidence.
    return max(max(0.0, 1 - (a[0] ^ b[0]).bit_count() / 20)
               * max(0.0, 1 - sum(abs(x-y) for x, y in zip(a[1], b[1])) / 255)
               for a in lhs for b in rhs)


def matches(conn, candidate, directory):
    identity = unique_identity(candidate['category'], candidate.get('attributes') or {})
    results = []
    for row in conn.execute('''SELECT i.*, a.document AS attributes_document FROM items i
                             LEFT JOIN item_attributes a ON a.item_id=i.id
                             WHERE i.condition NOT IN ('disposed','incoming')'''):
        document = json.loads(row['attributes_document']) if row['attributes_document'] else {}
        other = unique_identity(row['category'], document)
        serial_match = any(value == other.get(key) for key, value in identity.items())
        serial_conflict = any(key in other and other[key] != value for key, value in identity.items())
        if serial_conflict:
            continue
        signals = {}
        for key in ('name', 'model'):
            left, right = normalized(candidate.get(key)), normalized(row[key])
            if left and right and not (key == 'name' and ('待确认' in left or '待识别' in left)):
                signals[key] = SequenceMatcher(None, left, right).ratio()
        visual = photo_similarity(candidate['photos'], json.loads(row['photos']), directory)
        if visual is not None:
            signals['photo'] = visual
        weight = sum(WEIGHTS[key] for key in signals)
        score = sum(WEIGHTS[key] * value for key, value in signals.items()) / weight if weight else 0
        if serial_match:
            score = 1.0
        if score < THRESHOLD:
            continue
        reasons = ['序列号一致（服务端原值比对）'] if serial_match else []
        labels = {'name': '名称相近', 'model': '型号相近', 'photo': '照片相似'}
        reasons += [f'{labels[key]} {value:.0%}' for key, value in signals.items() if value >= .6]
        results.append({'item_id': row['id'], 'name': row['name'], 'model': row['model'],
                        'location_id': row['location_id'], 'score': round(score, 4),
                        'same_identity': serial_match, 'reasons': reasons,
                        'signals': {key: round(value, 4) for key, value in signals.items()}})
    return sorted(results, key=lambda result: (-result['score'], result['item_id']))[:10]
