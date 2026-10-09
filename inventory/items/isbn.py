"""ISBN syntax/check digits, shared by lookup and attribute validation."""
import re
import unicodedata


def normalize_isbn(value):
    if not isinstance(value, str):
        raise ValueError('ISBN 需为文本')
    value = unicodedata.normalize('NFKC', value).strip().upper()
    value = ''.join('-' if unicodedata.category(char) == 'Pd' or char == '−' else char for char in value)
    value = re.sub(r'^ISBN(?:\s*-?\s*(?:10|13)(?=\s|:))?\s*:?\s*', '', value)
    value = re.sub(r'[\s-]', '', value)
    if re.fullmatch(r'[0-9]{9}[0-9X]', value):
        digits = [10 if char == 'X' else int(char) for char in value]
        if sum((10 - index) * digit for index, digit in enumerate(digits)) % 11:
            raise ValueError('ISBN-10 校验位错误，请核对封底或版权页')
        value = '978' + value[:9]
        return value + str((-sum(int(char) * (1 if index % 2 == 0 else 3)
                                     for index, char in enumerate(value))) % 10)
    if not re.fullmatch(r'97[89][0-9]{10}', value):
        raise ValueError('请输入 ISBN-10 或以 978/979 开头的 ISBN-13')
    if sum(int(char) * (1 if index % 2 == 0 else 3) for index, char in enumerate(value)) % 10:
        raise ValueError('ISBN-13 校验位错误，请核对封底或版权页')
    return value
