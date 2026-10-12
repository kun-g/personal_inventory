"""Copy purchase evidence into the data directory so backups can move it."""
from pathlib import Path
import os
import shutil

EVIDENCE_DIR = 'purchase-evidence'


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


def _rewrite(document, kind, mapping):
    if kind == 'orders':
        document['evidence_files'] = [mapping.get(name, name) for name in document.get('evidence_files') or []]
        if mapping:
            document['evidence_root'] = EVIDENCE_DIR
        return
    for entry in document.get('evidence') or []:
        if isinstance(entry, dict) and entry.get('file') in mapping:
            entry['file'] = mapping[entry['file']]
    preview = document.get('preview')
    if isinstance(preview, dict) and preview.get('file') in mapping:
        preview['file'] = mapping[preview['file']]
    for entry in (document.get('field_evidence') or {}).values():
        if isinstance(entry, dict) and entry.get('file') in mapping:
            entry['file'] = mapping[entry['file']]


def relocate_bundle(data_dir, evidence_root, bundle, *, copy):
    """Rewrite paths for files that exist. copy=False does not create directories."""
    root = Path(evidence_root).resolve()
    data_dir = Path(data_dir).resolve()
    for kind, rows in (('orders', bundle['orders']), ('lines', bundle['lines'])):
        for document in rows:
            mapping = {}
            for relative in _files(document, kind):
                source = (root / relative).resolve()
                if not source.is_relative_to(root) or not source.is_file():
                    continue
                stored = f'{EVIDENCE_DIR}/{relative}'
                mapping[relative] = stored
                if not copy:
                    continue
                target = data_dir / stored
                target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                if not target.is_file() or target.read_bytes() != source.read_bytes():
                    temporary = target.with_name(target.name + '.tmp')
                    shutil.copyfile(source, temporary)
                    os.chmod(temporary, 0o600)
                    temporary.replace(target)
            _rewrite(document, kind, mapping)


def stored_evidence_paths(conn):
    """Data-relative evidence paths referenced by purchase documents."""
    import json
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    found = set()

    def walk(value):
        if isinstance(value, str) and value.startswith(f'{EVIDENCE_DIR}/') and '..' not in Path(value).parts:
            found.add(value)
        elif isinstance(value, dict):
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    if 'purchase_orders' in names:
        for (raw,) in conn.execute('SELECT document FROM purchase_orders'):
            walk(json.loads(raw))
    if 'purchase_lines' in names:
        for (raw,) in conn.execute('SELECT document FROM purchase_lines'):
            walk(json.loads(raw))
    if 'item_purchase_links' in names:
        for (raw,) in conn.execute('SELECT evidence FROM item_purchase_links'):
            walk(json.loads(raw))
    return sorted(found)
