"""Private, consistent database snapshots made before schema changes.

Application backup archives also include purchase evidence copied into the data directory.
"""
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import uuid

from inventory.purchases.service import EVIDENCE_DIR, stored_evidence_paths


def snapshot(database, *, prefix):
    """Caller holds BEGIN IMMEDIATE; a separate reader backs up committed pages."""
    database = Path(database).resolve()
    directory = database.parent / 'backups'
    directory.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    target = directory / f'{prefix}-{stamp}-{uuid.uuid4().hex}.sqlite3'
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(target)) as saved:
                source.backup(saved)
                if saved.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise sqlite3.DatabaseError('迁移前备份完整性检查失败')
        with target.open('rb') as saved:
            os.fsync(saved.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return str(target)


def evidence_members(data):
    """Files under purchase-evidence/, relative to the data directory."""
    root = Path(data).resolve() / EVIDENCE_DIR
    if not root.is_dir():
        return []
    members = []
    for path in sorted(root.rglob('*')):
        if path.is_file() and not path.name.endswith('.tmp'):
            members.append((path.relative_to(root.parent).as_posix(), path))
    return members


def member_allowed(name):
    path = Path(name)
    if name in ('inventory.sqlite3', 'backup.json'):
        return True
    if path.is_absolute() or '..' in path.parts:
        return False
    if len(path.parts) == 2 and path.parts[0] == 'photos':
        return True
    return len(path.parts) >= 2 and path.parts[0] == EVIDENCE_DIR


def missing_evidence(conn, data):
    data = Path(data)
    return [relative for relative in stored_evidence_paths(conn) if not (data / relative).is_file()]
