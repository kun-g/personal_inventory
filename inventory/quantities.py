"""Numeric bounds shared with inventory writes, and conservative intake quote parsing."""
import math
import operator
import re
from decimal import Decimal, localcontext


def quantity_value(value):
    """Return an inventory quantity or raise ValueError, including for bool and non-finite values."""
    try:
        if isinstance(value, bool):
            raise ValueError()
        number = float(value)
        if not math.isfinite(number) or not 0 <= number <= 1e9:
            raise ValueError()
        return number
    except (TypeError, OverflowError) as exc:
        raise ValueError() from exc


def exact_result(value):
    """Convert a final Decimal balance without silently losing a stock change."""
    from inventory.errors import DomainError
    result = float(value)
    if Decimal(str(result)) != value:
        raise DomainError('quantity_precision', '数量变化小于库存存储精度，请改用更小的单位并重新盘点')
    return result


def _arithmetic(left, right, operation):
    from inventory.errors import DomainError
    left, right = Decimal(str(left)), Decimal(str(right))
    if not left.is_finite() or not right.is_finite():
        raise DomainError('invalid_quantity', '数量必须是有限数值')
    # Align both operands' least significant places, with one extra digit for
    # carry. Never round away a change before exact_result can check storage.
    with localcontext() as arithmetic:
        arithmetic.prec = max(left.adjusted(), right.adjusted()) - min(
            left.as_tuple().exponent, right.as_tuple().exponent) + 2
        return exact_result(operation(left, right))


def add(left, right):
    """Add validated quantities, rejecting a final balance storage cannot preserve."""
    return _arithmetic(left, right, operator.add)


def subtract(left, right):
    """Subtract validated quantities without rounding away a stock change."""
    return _arithmetic(left, right, operator.sub)


ZH_DIGITS = {word: value for value, word in enumerate('零一二三四五六七八九')}
ZH_DIGITS.update({'〇': 0, '两': 2})
COUNT_UNITS = set('件块个袋根本台只张盒包套对双条瓶罐支枚颗把卷片组束捆串节部辆盘筒管桶盏盆棵份箱副打粒册')
OTHER_UNITS = {'米', '厘米', '毫米', '千米', '毫升', '升', '寸', '英寸', '英尺',
               '克', '千克', '公斤', '斤', '吨', '瓦', '伏', '安', '毫安', '毫安时',
               '元', '块钱', '美元', '角', '分', '个月', '月', '天', '年', '小时', '分钟', '秒', '岁',
               'm', 'cm', 'mm', 'km', 'ml', 'l', 'g', 'kg', 'w', 'v', 'a', 'mah', 'gb', 'tb', 'mb'}
NUMERAL = r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|[零〇一二两三四五六七八九十百千万亿点几]+)(?:多|余)?'
UNIT = '|'.join(re.escape(u) for u in sorted(COUNT_UNITS | OTHER_UNITS, key=lambda u: (-len(u), u)))
# Only numbers immediately followed by a unit are counts. Numeric characters in names are not tokens.
PAIR = re.compile(r'(?<![A-Za-z0-9零〇一二两三四五六七八九十百千万亿点几.+\-])'
                  r'(?P<number>' + NUMERAL + r')\s*(?P<modifier>来)?\s*(?P<unit>' + UNIT + r')', re.I)
RANGE = re.compile(r'(?<![A-Za-z0-9零〇一二两三四五六七八九十百千万亿点几.+\-])'
                   r'(?P<left>' + NUMERAL + r')\s*(?P<left_unit>' + UNIT + r')?\s*'
                   r'(?:、|到|至|~|～|或(?:者)?|[-–—])\s*(?P<right>' + NUMERAL + r')\s*(?P<right_unit>' + UNIT + r')?', re.I)
APPROXIMATE = re.compile(r'大概|大约|约莫|约|左右|上下|差不多|估计|将近|接近|近|可能|应该|大致|出头')
VAGUE = re.compile(r'几|一些|若干|数十|数百|多于|少于|至少|至多|以上|以下|超过|不到|[0-9十百千万亿](?:多|余)')
CLAUSE_END = re.compile(r'[，,、。！？!?；;\n]|(?<![0-9])\.|\.(?![0-9])')
MONEY = re.compile(r'块\s*(?:钱|[0-9一二两三四五六七八九])|人民币|售价|价格|价钱|金额|花了|花费|[¥￥$]')
VERB = r'(?:设为|设置(?:为)?|改为|改成|记为|写成|写为|填(?:入|为|成)?|写)'
ASSIGNMENT = re.compile(r'数量.{0,8}' + VERB + r'|' + VERB + r'\s*(?:数量\s*)?(?:' + NUMERAL + r'|大概|大约|约)')
NEGATION = re.compile(r'不是|并非|非\s*[0-9零〇一二两三四五六七八九十百]|没有|不够|不足|不止')
UNCLEAR = re.compile(r'数量.{0,8}(?:未知|不详|不清|不确定)|数不清|没数过|不知道.*(?:数量|几个|多少)')


def chinese_integer(text):
    """Unambiguous common integers through 999; colloquial '一百二' is deliberately rejected."""
    if text in ZH_DIGITS:
        return ZH_DIGITS[text]
    tens = re.fullmatch(r'([一二三四五六七八九]?)十([一二三四五六七八九]?)', text)
    if tens:
        return ZH_DIGITS.get(tens[1], 1) * 10 + ZH_DIGITS.get(tens[2], 0)
    hundreds = re.fullmatch(r'([一二两三四五六七八九]?)百(.*)', text)
    if hundreds:
        base = ZH_DIGITS.get(hundreds[1], 1) * 100
        tail = hundreds[2]
        if not tail:
            return base
        if re.fullmatch(r'零[一二三四五六七八九]', tail):
            return base + ZH_DIGITS[tail[1]]
        if re.fullmatch(r'[一二三四五六七八九]十[一二三四五六七八九]?', tail):
            return base + chinese_integer(tail)
    return None


def clause_at(text, position):
    start = 0
    for end in CLAUSE_END.finditer(text):
        if position < end.start():
            return text[start:end.start()]
        start = end.end()
    return text[start:]


def mentions(text):
    for match in PAIR.finditer(text):
        # 零件 is an item name; the explicit count 零 件 / 零个 is still supported.
        if match['number'] == '零' and match['unit'] == '件' and match.end('number') == match.start('unit'):
            continue
        yield match


def is_count(text, match):
    unit = match['unit']
    if unit not in COUNT_UNITS:
        return False
    tail = text[match.end():].lstrip()
    if tail.startswith(('装', '套装')) or (unit == '件' and tail.startswith('套')):
        return False
    if unit == '个' and tail.startswith(('月', '小时', '年', '天')):
        return False
    if unit == '张' and tail.startswith(('照片', '相片', '图片', '截图')):
        return False
    return not MONEY.search(clause_at(text, match.start()))


def count_ranges(text):
    # Detect ranges before splitting clauses: the comma-like 、 is also a range separator.
    for match in RANGE.finditer(text):
        left, right = match['left_unit'], match['right_unit']
        if left and right and left != right:
            continue
        if (right or left) and (right or left) not in COUNT_UNITS:
            continue
        yield match.span()


def has_quantity_information(text):
    """Distinguish absent counts (default one) from counts that must remain unknown."""
    if ASSIGNMENT.search(text) or UNCLEAR.search(text) or any(count_ranges(text)):
        return True
    matches = list(mentions(text))
    if any(is_count(text, m) for m in matches):
        return True
    # Amounts, dimensions, durations and photo counts do not turn a default into unknown.
    remaining = list(text)
    for match in matches:
        remaining[match.start():match.end()] = ' ' * (match.end() - match.start())
    return bool(VAGUE.search(''.join(remaining)))


def parsed_count(text, match):
    if not is_count(text, match):
        return None
    if any(start <= match.start('number') < end for start, end in count_ranges(text)):
        return None
    clause = clause_at(text, match.start())
    if VAGUE.search(clause) or ASSIGNMENT.search(clause) or NEGATION.search(clause):
        return None
    token = match['number']
    value = Decimal(token) if re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', token) else chinese_integer(token)
    if value is None:
        return None
    precision = 'estimate' if match['modifier'] or APPROXIMATE.search(clause) else 'exact'
    return value, precision


def grounded_quantity(quote, unit, quantity, precision, sources, used=()):
    matches = [m for m in mentions(quote) if is_count(quote, m)]
    if len(matches) != 1:
        return None
    match = matches[0]
    parsed = parsed_count(quote, match)
    if match['unit'] != unit or parsed != (Decimal(str(quantity)), precision):
        return None
    for source_id, source in sources:
        source_matches = list(mentions(source))
        for occurrence in re.finditer(re.escape(quote), source):
            start, end = (occurrence.start() + offset for offset in match.span('number'))
            full = next((m for m in source_matches if m.span('number') == (start, end) and m['unit'] == unit), None)
            if full is None or parsed_count(source, full) != parsed:
                continue
            evidence = f'{source_id}:{start}:{end}'
            if evidence not in used:
                return [evidence]
    return None


def quantity_locked(row, batch):
    """This state survives regrouping and draft saves; it only gates automatic extraction."""
    return row.get('quantity_locked') is True or sum(bool(batch.get('photo_notes',{}).get(p,'').strip()) for p in set(row['photos']))>1
