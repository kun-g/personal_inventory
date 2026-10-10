"""Compare parsed SQLite metadata and SQL without erasing lexical boundaries."""
from contextlib import closing
import re
import sqlite3

from inventory.migrations.remove_projects import TABLES

TOKENS = re.compile(r'''(?P<quoted>'(?:''|[^'])*'|"(?:""|[^"])*"|`(?:``|[^`])*`|\[[^\]]*\])|(?P<comment>--[^\n]*|/\*.*?\*/)|[\w$]+|!=|<>|<=|>=|==|\|\||->>|->|\S''', re.S)


def _tokens(sql):
    return tuple(match[0] if match.lastgroup == 'quoted' else match[0].lower()
                 for match in TOKENS.finditer(sql) if match.lastgroup != 'comment')


def _definition(sql):
    tokens = _tokens(sql)
    if tokens[:2] != ('create', 'table'):
        return tokens  # Index expressions, predicates and trigger bodies retain order.
    start = tokens.index('(')
    parts, part, depth = [], [], 0
    for offset, token in enumerate(tokens[start + 1:], start + 1):
        if token == ')' and depth == 0:
            parts.append(tuple(part))
            # ALTER ADD may change column order. Constraints within a definition
            # and trailing options such as WITHOUT ROWID remain significant.
            return tokens[:start] + (tuple(sorted(parts)),) + tokens[offset + 1:]
        if token == ',' and depth == 0:
            parts.append(tuple(part))
            part = []
            continue
        if token == '(':
            depth += 1
        elif token == ')':
            depth -= 1
        part.append(token)
    return tokens


def _table(conn, table):
    # Skip physical column positions, retaining generated/hidden-column metadata.
    columns = {r[1]: (r[2].upper(), r[3], _tokens(r[4]) if r[4] is not None else None, r[5], r[6])
               for r in conn.execute('SELECT * FROM pragma_table_xinfo(?)', (table,))}
    indexes = {}
    for row in conn.execute('SELECT * FROM pragma_index_list(?)', (table,)):
        entries = tuple((r[0], r[1] if r[1] < 0 else None, r[2], r[3], r[4], r[5])
                        for r in conn.execute('SELECT * FROM pragma_index_xinfo(?) ORDER BY seqno', (row[1],)))
        # index_list.seq and index_xinfo.cid are allocation/order details; index
        # key order, rowid/expression identity, collation and uniqueness are not.
        indexes[row[1]] = (row[2], row[3], row[4], entries)
    foreign_keys = {}
    for row in conn.execute('SELECT * FROM pragma_foreign_key_list(?) ORDER BY id,seq', (table,)):
        foreign_keys.setdefault(row[0], []).append(tuple(row)[1:])
    return columns, indexes, sorted((tuple(rows) for rows in foreign_keys.values()), key=repr)


def compare_baseline(conn, baseline):
    """Return all mismatches and unsupported additions, without touching conn."""
    from inventory.migrations.runner import statements
    with closing(sqlite3.connect(':memory:')) as reference:
        for sql in statements(baseline.read_text(encoding='utf-8')):
            reference.execute(sql)
        read_objects = lambda db: {(r[0], r[1]): (r[2], _definition(r[3])) for r in db.execute(
            'SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL')}
        expected, actual = read_objects(reference), read_objects(conn)
        problems = {name for kind, name in expected.keys() | actual.keys()
                    if expected.get((kind, name)) != actual.get((kind, name))}
        labels = {'table': '表', 'index': '索引', 'trigger': '触发器', 'view': '视图'}
        retired = {name for kind, name in actual if kind == 'table' and name in TABLES}
        extras = {f'{labels[kind]} {name}' for kind, name in actual.keys() - expected.keys()
                  if not (kind == 'table' and name in retired
                          or kind in ('index', 'trigger') and actual[kind, name][0] in retired)}
        for kind, name in expected.keys() & actual.keys():
            if kind != 'table':
                continue
            wanted, present = _table(reference, name), _table(conn, name)
            if wanted != present:
                problems.add(name)
            extras.update(f'列 {name}.{column}' for column in present[0].keys() - wanted[0].keys())
            extras.update(f'索引 {index}' for index in present[1].keys() - wanted[1].keys())
    return dict(problems=sorted(problems), extra_objects=sorted(extras))
