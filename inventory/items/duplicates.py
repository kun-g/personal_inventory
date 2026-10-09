"""Local, explainable candidate matching; no model/network or writes."""
import json
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

from PIL import Image, ImageOps, ImageStat

from inventory.items.attribute_schema import schema_for

THRESHOLD = 0.72
WEIGHTS = {'name': 0.4, 'model': 0.35, 'photo': 0.25}
MIN_TEXT_SCORE = 0.55


def normalized(value):
    return re.sub(r'[^\w]', '', unicodedata.normalize('NFKC', value or '').casefold())


def unique_identity(category, document):
    # ISBN identifies an edition, not one physical copy. Only masked identity
    # parameters (currently serials) identify an individual owned object.
    specs = (schema_for(category) or {}).get('parameters', {})
    return {key: fact['value'].strip() for key, fact in document.get('parameters', {}).items()
            if specs.get(key, {}).get('identity') and specs[key].get('mask')
            and fact.get('value', '').strip() and '•' not in fact['value']}


@lru_cache(maxsize=16384)
def _fingerprint(path, modified, size):
    # Covers 1000 shares × 8 previews plus candidate photos without scan thrashing.
    try:
        with Image.open(path) as image:
            image.draft('RGB', (160, 160))
            image = ImageOps.exif_transpose(image).convert('RGB')
            gray = image.convert('L').resize((9, 8), Image.Resampling.LANCZOS)
            if ImageStat.Stat(gray).stddev[0] < 5:
                return None
            pixels = list(gray.tobytes())
            bits = sum((pixels[y * 9 + x] > pixels[y * 9 + x + 1]) << (y * 8 + x)
                       for y in range(8) for x in range(8))
            return bits, ImageStat.Stat(image.resize((16, 16))).mean
    except (OSError, ValueError):
        return None


def fingerprint(directory, photo):
    if directory is None or not re.fullmatch(r'[0-9a-f]{64}\.preview\.jpg', photo):
        return None
    path = directory / photo
    try:
        stat = path.stat()
    except OSError:
        return None
    return _fingerprint(str(path), stat.st_mtime_ns, stat.st_size)


def photo_similarity(left, right, directory, *, cache=None):
    if set(left) & set(right):
        return 1.0
    cache = {} if cache is None else cache
    def read(photo):
        if photo not in cache:
            cache[photo] = fingerprint(directory, photo)
        return cache[photo]
    lhs = [fp for p in left if (fp := read(p)) is not None]
    rhs = [fp for p in right if (fp := read(p)) is not None]
    if not lhs or not rhs:
        return None
    # Random dHashes often agree on half their bits: that is not positive evidence.
    return max(max(0.0, 1 - (a[0] ^ b[0]).bit_count() / 20)
               * max(0.0, 1 - sum(abs(x-y) for x, y in zip(a[1], b[1])) / 255)
               for a in lhs for b in rhs)


def compare(candidate, item, document, directory, *, cache=None, identity=None, names=None):
    identity = unique_identity(candidate['category'], candidate.get('attributes') or {}) if identity is None else identity
    other = unique_identity(item['category'], document)
    serial_match = any(value == other.get(key) for key, value in identity.items())
    serial_conflict = any(key in other and other[key] != value for key, value in identity.items())
    names = names or {key: normalized(candidate.get(key)) for key in ('name', 'model')}
    signals = {}
    for key in ('name', 'model'):
        left, right = names[key], normalized(item[key])
        if left and right and not (key == 'name' and any(word in left or word in right for word in ('待确认', '待识别'))):
            signals[key] = SequenceMatcher(None, left, right).ratio()
    weight = sum(WEIGHTS[key] for key in signals)
    text_score = sum(WEIGHTS[key] * value for key, value in signals.items()) / weight if weight else 0
    photos = json.loads(item['photos']) if isinstance(item['photos'], str) else item['photos']
    shared_photo = bool(set(candidate['photos']) & set(photos))
    # A shared ID costs no decoding; otherwise weak names/models cannot trigger a scan.
    if not serial_conflict and (shared_photo or not serial_match and text_score >= MIN_TEXT_SCORE):
        visual = photo_similarity(candidate['photos'], photos, directory, cache=cache)
        if visual is not None:
            signals['photo'] = visual
    weight = sum(WEIGHTS[key] for key in signals)
    score = sum(WEIGHTS[key] * value for key, value in signals.items()) / weight if weight else 0
    # A lone generic name (or a photo with no corroboration) cannot clear the threshold.
    if len(signals) < 2:
        score = min(score, 0.60)
    if serial_match:
        score = 1.0
    if serial_conflict:
        score = 0.0
    likely_same = serial_match or signals.get('photo', 0) >= .8 and text_score >= THRESHOLD
    reasons = ['序列号一致（服务端原值比对）'] if serial_match else []
    labels = {'name': '名称相近', 'model': '型号相近', 'photo': '照片相似'}
    reasons += [f'{labels[key]} {value:.0%}' for key, value in signals.items() if value >= .6]
    if not likely_same:
        reasons.append('可能是同款的另一件；请确认实物与数量')
    return {'item_id': item['id'], 'name': item['name'], 'model': item['model'],
            'location_id': item['location_id'], 'score': score,
            'same_identity': serial_match and not serial_conflict, 'reasons': reasons,
            'suggested_action': 'same_item' if likely_same and not serial_conflict else 'new_item',
            'signals': {key: round(value, 4) for key, value in signals.items()}}


def matches(conn, candidate, directory):
    identity = unique_identity(candidate['category'], candidate.get('attributes') or {})
    names = {key: normalized(candidate.get(key)) for key in ('name', 'model')}
    cache, results = {}, []
    for row in conn.execute('''SELECT i.*, a.document AS attributes_document FROM items i
                             LEFT JOIN item_attributes a ON a.item_id=i.id
                             WHERE i.condition NOT IN ('disposed','incoming')'''):
        document = json.loads(row['attributes_document']) if row['attributes_document'] else {}
        result = compare(candidate, row, document, directory, cache=cache, identity=identity, names=names)
        if result['score'] >= THRESHOLD:
            results.append(result)
    certain = sorted((r for r in results if r['same_identity']), key=lambda r: r['item_id'])
    similar = sorted((r for r in results if not r['same_identity']), key=lambda r: (-r['score'], r['item_id']))
    return certain + similar[:max(0, 10 - len(certain))]
