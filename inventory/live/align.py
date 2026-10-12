"""Time-align a video segment with live stills. Uncertain overlaps are kept."""


def normalize_name(value):
    if not isinstance(value, str):
        return ''
    return ''.join(char.lower() for char in value if not char.isspace())


def relation(segment_name, label):
    """same only when the normalized names are equal.

    A name that merely contains the other is uncertain: the candidate stays,
    with a note, instead of being dropped as a duplicate.
    """
    left, right = normalize_name(segment_name), normalize_name(label)
    if len(left) < 2 or len(right) < 2:
        return 'uncertain'
    if left == right:
        return 'same'
    if left in right or right in left:
        return 'uncertain'
    return 'different'


def coverage(segment, name, captures):
    """Return covered=True only when a still inside the segment is the same item.

    A still whose time falls in the segment but whose identity is unclear stays,
    with a note the reviewer can see. A clearly different name is a separate item.
    """
    try:
        start, end = float(segment['start']), float(segment['end'])
    except (KeyError, TypeError, ValueError):
        return {'covered': False, 'note': ''}
    if end < start:
        start, end = end, start
    inside = []
    for capture in captures or []:
        offset = capture.get('offset_seconds')
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            continue
        if start <= float(offset) <= end:
            inside.append(capture)
    if not inside:
        return {'covered': False, 'note': ''}
    judged = [(relation(name, capture.get('label') or ''), capture) for capture in inside]
    if any(kind == 'same' for kind, _capture in judged):
        return {'covered': True, 'note': ''}
    indexes = []
    for kind, capture in judged:
        if kind != 'uncertain':
            continue
        index = capture.get('item_index')
        if isinstance(index, bool) or not isinstance(index, int) or index in indexes:
            continue
        indexes.append(index)
    if not indexes:
        return {'covered': False, 'note': ''}
    indexes.sort()
    joined = '、'.join(str(index) for index in indexes)
    return {'covered': False, 'note': f'可能和实时抓拍第 {joined} 件重复'}
