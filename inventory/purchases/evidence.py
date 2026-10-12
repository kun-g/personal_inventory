"""Copy purchase evidence into the data directory so backups can move it."""
from pathlib import Path
import json
import os
import re
import shutil
from urllib.parse import urlsplit, urlunsplit

from inventory.errors import DomainError

EVIDENCE_DIR = 'purchase-evidence'
_IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.heic', '.avif'}
_TEXT_SUFFIXES = {'.txt', '.md', '.html', '.htm'}
_PRIVATE_LINE = re.compile(r'收货人|收件人|收货地址|详细地址|联系电话|手机号码|手机号|电话[:：\s]|地址[:：]')
_URL = re.compile(r'https?://[^\s]+')


def _relative(value):
    if not isinstance(value, str) or not value or value.startswith(f'{EVIDENCE_DIR}/'):
        return None
    return value.replace('\\', '/')


def _files(document, kind):
    found = []
    if kind == 'orders':
        found.extend(name for name in document.get('evidence_files') or [] if _relative(name))
    else:
        for entry in document.get('evidence') or []:
            if isinstance(entry, dict) and _relative(entry.get('file')):
                found.append(entry['file'])
        preview = document.get('preview')
        if isinstance(preview, dict) and _relative(preview.get('file')):
            found.append(preview['file'])
        fields = document.get('field_evidence') or {}
        if isinstance(fields, dict):
            for entry in fields.values():
                if isinstance(entry, dict) and _relative(entry.get('file')):
                    found.append(entry['file'])
    return found


def _strip_url(value):
    parts = urlsplit(value)
    if parts.scheme not in ('http', 'https'):
        return value
    return urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))


def _redact_text(value):
    kept = []
    for line in value.splitlines():
        if _PRIVATE_LINE.search(line):
            continue
        kept.append(_URL.sub(lambda match: _strip_url(match.group(0)), line))
    return '\n'.join(kept)


def _redact_json(value):
    if isinstance(value, dict):
        redacted = {}
        for key, child in value.items():
            if key in ('text', 'innerText', 'payment_info') and isinstance(child, str):
                redacted[key] = _redact_text(child)
            elif isinstance(child, str) and (key in ('url', 'detail_url', 'href', 'image_url', 'product_url')
                                              or child.startswith(('http://', 'https://'))):
                redacted[key] = _strip_url(child)
            else:
                redacted[key] = _redact_json(child)
        return redacted
    if isinstance(value, list):
        return [_redact_json(child) for child in value]
    if isinstance(value, str) and value.startswith(('http://', 'https://')):
        return _strip_url(value)
    return value


def redact_evidence_bytes(source):
    """Images stay byte-for-byte. Text evidence drops shipping lines and URL queries."""
    suffix = source.suffix.lower()
    raw = source.read_bytes()
    if suffix in _IMAGE_SUFFIXES:
        return raw
    if suffix == '.json':
        try:
            parsed = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return raw
        redacted = _redact_json(parsed)
        if redacted == parsed:
            return raw
        return json.dumps(redacted, ensure_ascii=False).encode('utf-8')
    if suffix in _TEXT_SUFFIXES:
        text = raw.decode('utf-8')
        redacted = _redact_text(text)
        return raw if redacted == text else redacted.encode('utf-8')
    return raw


def _inside(data_dir, path):
    try:
        return path.resolve().is_relative_to(data_dir.resolve())
    except OSError:
        return False


def _assert_copy_target(data_dir, target):
    evidence_dir = data_dir / EVIDENCE_DIR
    if evidence_dir.is_symlink() and not _inside(data_dir, evidence_dir):
        raise DomainError('invalid', '购买证据目录不能指向数据目录之外')
    if not _inside(data_dir, target if target.exists() or target.is_symlink() else target.parent / target.name):
        raise DomainError('invalid', '购买证据不能写到数据目录之外')


def _stored_inside(data_dir, relative):
    path = data_dir / EVIDENCE_DIR / relative
    return path.is_file() and not path.is_symlink() and _inside(data_dir, path)


def _rewrite(document, kind, mapping, skipped):
    def placed(name):
        key = name.replace('\\', '/') if isinstance(name, str) else name
        if key in mapping:
            return mapping[key]
        if isinstance(key, str) and key.startswith(f'{EVIDENCE_DIR}/'):
            return key
        return None

    if kind == 'orders':
        document['evidence_files'] = [stored for name in document.get('evidence_files') or []
                                      if (stored := placed(name))]
    else:
        for entry in document.get('evidence') or []:
            if isinstance(entry, dict) and isinstance(entry.get('file'), str):
                stored = placed(entry['file'])
                if stored:
                    entry['file'] = stored
                elif _relative(entry['file']) in skipped:
                    entry.pop('file', None)
                    entry['missing'] = True
        preview = document.get('preview')
        if isinstance(preview, dict) and isinstance(preview.get('file'), str):
            stored = placed(preview['file'])
            if stored:
                preview['file'] = stored
            elif _relative(preview['file']) in skipped:
                preview.pop('file', None)
                preview['missing'] = True
        for entry in (document.get('field_evidence') or {}).values():
            if isinstance(entry, dict) and isinstance(entry.get('file'), str):
                stored = placed(entry['file'])
                if stored:
                    entry['file'] = stored
                elif _relative(entry['file']) in skipped:
                    entry.pop('file', None)
                    entry['missing'] = True
    if kind == 'orders' and (mapping or document.get('evidence_files')):
        document['evidence_root'] = EVIDENCE_DIR
    if skipped:
        document['evidence_missing'] = skipped


def relocate_bundle(data_dir, evidence_root, bundle, *, copy):
    """Map files into purchase-evidence/. Missing sources are listed, not left as dangling paths."""
    root = Path(evidence_root).resolve()
    data_dir = Path(data_dir).resolve()
    if copy:
        evidence_dir = data_dir / EVIDENCE_DIR
        if evidence_dir.is_symlink() and not _inside(data_dir, evidence_dir):
            raise DomainError('invalid', '购买证据目录不能指向数据目录之外')
    missing = []
    for kind, rows in (('orders', bundle['orders']), ('lines', bundle['lines'])):
        for document in rows:
            mapping, skipped = {}, []
            for relative in _files(document, kind):
                source = (root / relative).resolve()
                stored = f'{EVIDENCE_DIR}/{relative}'
                source_ok = source.is_file() and source.is_relative_to(root)
                if source_ok:
                    if copy:
                        target = data_dir / stored
                        _assert_copy_target(data_dir, target)
                        target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                        payload = redact_evidence_bytes(source)
                        if not target.is_file() or target.read_bytes() != payload:
                            temporary = target.with_name(target.name + '.tmp')
                            temporary.write_bytes(payload)
                            os.chmod(temporary, 0o600)
                            temporary.replace(target)
                    mapping[relative] = stored
                elif _stored_inside(data_dir, relative):
                    mapping[relative] = stored
                else:
                    skipped.append(relative)
                    missing.append(relative)
            _rewrite(document, kind, mapping, skipped)
    return missing


def stored_evidence_paths(conn):
    """Registered evidence file fields only. Free text is not a file reference."""
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    found = set()

    def add(value):
        if isinstance(value, str) and value.startswith(f'{EVIDENCE_DIR}/') and '..' not in Path(value).parts:
            found.add(value)

    def collect(document, kind):
        if kind == 'orders':
            for name in document.get('evidence_files') or []:
                add(name)
            return
        for entry in document.get('evidence') or []:
            if isinstance(entry, dict):
                add(entry.get('file'))
        preview = document.get('preview')
        if isinstance(preview, dict):
            add(preview.get('file'))
        fields = document.get('field_evidence') or {}
        if isinstance(fields, dict):
            for entry in fields.values():
                if isinstance(entry, dict):
                    add(entry.get('file'))

    if 'purchase_orders' in names:
        for (raw,) in conn.execute('SELECT document FROM purchase_orders'):
            collect(json.loads(raw), 'orders')
    if 'purchase_lines' in names:
        for (raw,) in conn.execute('SELECT document FROM purchase_lines'):
            collect(json.loads(raw), 'lines')
    return sorted(found)
