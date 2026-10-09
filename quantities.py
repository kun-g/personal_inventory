"""Numeric bounds shared with inventory writes, and conservative intake quote parsing."""
import math
import re
from decimal import Decimal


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


# Consume the whole numeric run so Chinese/Arabic suffixes cannot become smaller counts.
NUMBER = re.compile(r'[0-9零〇一二两三四五六七八九十百千万亿点几多.+\-]+')
APPROXIMATE = re.compile(r'大概|大约|约|左右|上下|差不多')
VAGUE = re.compile(r'几|一些|若干|数十|数百|多于|少于|至少|至多|以上|以下|超过|不到|余')
SENTENCE_END = re.compile(r'[。！？!?；;\n]|(?<![0-9])\.|\.(?![0-9])')
MONEY = re.compile(r'块\s*钱|元(?!件|器|素)|人民币|售价|价格|价钱|金额|花了|花费|[¥￥$]')
ASSIGNMENT = re.compile(r'数量.{0,8}(?:设为|设置|改为|改成|填为|填入)')
MEASURES = {'米', '厘米', '毫米', '千米', '毫升', '升', '寸', '英寸', '英尺',
            '克', '千克', '公斤', '斤', '吨', '瓦', '伏', '安', '毫安', '毫安时',
            'm', 'cm', 'mm', 'km', 'ml', 'l', 'g', 'kg', 'w', 'v', 'a', 'mah',
            'gb', 'tb', 'mb', '元', '块钱', '美元', '角', '分'}
ZH_DIGITS = {word: value for value, word in enumerate('零一二三四五六七八九')}
ZH_DIGITS.update({'〇': 0, '两': 2})
COUNT_UNITS = set('件块个袋根本台只张盒包套对双条瓶罐支枚颗把卷片组束捆串节部辆盘筒管桶盏盆棵份箱副套打粒把册')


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


def sentence_at(text, position):
    start = 0
    for end in SENTENCE_END.finditer(text):
        if position < end.start():
            return text[start:end.start()]
        start = end.end()
    return text[start:]


def parse_quote(quote, unit):
    """Find exactly one concrete number followed by its unit; never infer specs or money."""
    if VAGUE.search(quote) or MONEY.search(quote) or ASSIGNMENT.search(quote):
        return None
    if unit.casefold() in MEASURES or unit not in COUNT_UNITS:
        return None
    # '一共' is a count introduction, not a second number.
    numbers = [m for m in NUMBER.finditer(quote) if not (m[0] == '一' and quote[m.end():].startswith('共'))]
    if len(numbers) != 1:
        return None
    match = numbers[0]
    token = match[0]
    if re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', token):
        value = Decimal(token)
    else:
        value = chinese_integer(token)
        if value is None:
            return None
    after = quote[match.end():].lstrip()
    if not after.startswith(unit):
        return None
    if after[len(unit):].lstrip().startswith('钱'):
        return None
    precision = 'estimate' if APPROXIMATE.search(quote) else 'exact'
    return value, precision, match.span()


def grounded_quantity(quote, unit, quantity, precision, sources):
    parsed = parse_quote(quote, unit)
    if parsed is None:
        return None
    value, expected_precision, number_span = parsed
    if value != Decimal(str(quantity)) or precision != expected_precision:
        return None
    for source in sources:
        # Examine every occurrence; an earlier occurrence may be part of a longer number.
        for occurrence in re.finditer(re.escape(quote), source):
            start, end = (occurrence.start() + offset for offset in number_span)
            if not any(m.span() == (start, end) for m in NUMBER.finditer(source)):
                continue
            sentence = sentence_at(source, start)
            if VAGUE.search(sentence) or MONEY.search(sentence) or ASSIGNMENT.search(sentence):
                continue
            if ('estimate' if APPROXIMATE.search(sentence) else 'exact') != precision:
                continue
            if source[end:].lstrip().startswith(unit + '钱'):
                continue
            # A canonical source sentence also prevents varying quote lengths from reusing a count.
            return ['quote:' + re.sub(r'\s+', '', quote), 'sentence:' + re.sub(r'\s+', '', sentence)]
    return None
