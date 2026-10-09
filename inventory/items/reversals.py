"""Authoritative version ancestry for snapshot undo; user reasons are never parsed."""
from inventory.errors import DomainError


def restorations(conn, item_id, entity):
    # Older standalone maintenance databases may predate the additive migration.
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_version_restorations'").fetchone():
        return {}
    return {row['version']: row['restored_version'] for row in conn.execute(
        'SELECT version,restored_version FROM item_version_restorations WHERE item_id=? AND entity=?',
        (item_id, entity))}


def record(ctx, item_id, entity, version, restored_version):
    if not 0 <= restored_version < version:
        raise RuntimeError('invalid restoration ancestry')
    ctx.conn.execute('''INSERT INTO item_version_restorations(item_id,entity,version,restored_version)
                        VALUES(?,?,?,?)''', (item_id, entity, version, restored_version))


def effective_version(version, links):
    while version in links:
        version = links[version]
    return version


def require_restored(conn, item_id, entity, current, expected):
    links = restorations(conn, item_id, entity)
    if effective_version(current, links) != effective_version(expected, links):
        label = '物品' if entity == 'item' else '属性'
        raise DomainError('version_conflict', f'合并后{label}仍有未撤销的变动，不能覆盖撤销',
                          details={'entity': entity, 'current': current})


def active_events(version, links, events):
    """Follow undo jumps, retaining only stock/composite events on this state path."""
    active = set()
    while version > 0:
        if version in links:
            version = links[version]
        else:
            if version in events:
                active.add(version)
            version -= 1
    return active
