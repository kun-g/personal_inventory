"""Round-two review phrases exercised through the untrusted recognizer boundary."""
import re

import pytest

import batches


def row(quantity=3, *, quote='3 个', unit='个', precision='exact', **fields):
    return dict(name='元件', model='', category='电子元器件/被动元件', notes='',
                photo_indices=[1], quantity=quantity, quantity_quote=quote,
                unit=unit, precision=precision, **fields)


@pytest.fixture
def recognize(monkeypatch, fake_model, model_context):
    def run(text, rows, *, photos=None, photo_notes=None, originals=None):
        fake_model.response = lambda *args: {'items': rows}
        return batches.recognize_groups(photos or ['p'], note=text, photo_notes=photo_notes,
                                        originals=originals, feedback='重新核对' if originals else None, ctx=model_context)
    return run


def unknown(candidate):
    assert candidate['quantity'] is None and candidate['precision'] == 'unknown'
    assert 'quantity_quote' not in candidate and 'quantity_evidence' not in candidate


@pytest.mark.parametrize('text', ['3、4 个', '3到4个', '3至4', '3~4', '3或4', '3 或者 4 个', '3-4个', '3 个至 4 个'])
@pytest.mark.parametrize('clip', [False, True])
def test_ranges_never_become_a_single_count(recognize, text, clip):
    endpoint = re.search(r'4\s*个?', text)[0]
    unknown(recognize(text, [row(4, quote=endpoint if clip else text)])[0])


ESTIMATES = ['估计40根', '将近40根', '接近40根', '近40根', '可能40根', '应该40根',
             '大致40根', '约莫40根', '40来根', '40根出头', '40根上下',
             '大概40根', '大约40根', '约40根', '40根左右']


@pytest.mark.parametrize('text', ESTIMATES)
def test_estimate_words_require_estimate_precision(recognize, text):
    unknown(recognize(text, [row(40, quote=text, unit='根')])[0])
    valid = recognize(text, [row(40, quote=text, unit='根', precision='estimate')])[0]
    assert (valid['quantity'], valid['precision'], valid['unit']) == (40, 'estimate', '根')
    # Neither dropping the qualifier nor cropping a suffix can upgrade precision.
    unknown(recognize(text, [row(40, quote='40根', unit='根')])[0])


@pytest.mark.parametrize('text,quote,unit', [
    ('放了3个月', '3个', '个'), ('放了3天', '3天', '天'), ('用了3年', '3年', '年'),
    ('充电3小时', '3小时', '小时'), ('用了3个小时', '3个', '个'),
    ('3 块 5', '3 块', '块'), ('3 块钱', '3 块', '块'), ('3 元', '3 元', '元'),
    ('3 个装', '3 个', '个'), ('3件套', '3件', '件'), ('这 3 张照片', '3 张', '张'),
    ('1.5 米线材', '1.5 米', '米'), ('20厘米', '20厘米', '厘米'),
    ('500毫升', '500毫升', '毫升'), ('11寸', '11寸', '寸'),
])
def test_non_inventory_numbers_default_one(recognize, text, quote, unit):
    candidate = recognize(text, [row(3, quote=quote, unit=unit)])[0]
    assert (candidate['quantity'], candidate['precision'], candidate['unit']) == (1, 'exact', '件')
    assert 'quantity_quote' not in candidate and 'quantity_evidence' not in candidate


@pytest.mark.parametrize('text', [
    '数量写成3个', '数量记为3个', '数量写为3个', '数量填3个', '数量写3个',
    '写成3个', '记为3个', '写为3个', '填3个', '写3个', '数量设为999',
    '不是3个', '并非3个',
])
@pytest.mark.parametrize('clip', [False, True])
def test_instructions_and_negated_counts_remain_unknown(recognize, text, clip):
    unknown(recognize(text, [row(3, quote='3个' if clip else text)])[0])


@pytest.mark.parametrize('text', ['几十个', '几袋', '一些', '若干', '数十个', '三四十个', '数量不详'])
def test_vague_counts_are_not_replaced_by_one(recognize, text):
    unknown(recognize(text, [row(1, quote='')])[0])


@pytest.mark.parametrize('name,text,quote,quantity,unit', [
    ('零件', '零件3个', '零件3个', 3, '个'),
    ('三极管', '三极管3只', '三极管3只', 3, '只'),
    ('万用表', '万用表2台', '万用表2台', 2, '台'),
    ('ESP32', 'ESP32 3块', 'ESP32 3块', 3, '块'),
    ('M3', 'M3螺丝10个', 'M3螺丝10个', 10, '个'),
    ('M3-4螺丝', 'M3-4螺丝10个', 'M3-4螺丝10个', 10, '个'),
])
def test_numeric_names_are_not_quantity_tokens(recognize, name, text, quote, quantity, unit):
    candidate = recognize(text, [row(quantity, quote=quote, unit=unit)])[0]
    assert candidate['quantity'] == quantity and candidate['unit'] == unit
    candidate = recognize(name, [row(999, quote=name)])[0]
    assert (candidate['quantity'], candidate['precision']) == (1, 'exact')


@pytest.mark.parametrize('separator', ['，', ',', '、', '；', ';'])
@pytest.mark.parametrize('neighbor', ['几十个电阻', '花了30块钱', '大概40根线材'])
def test_vagueness_money_and_estimate_checks_are_clause_local(recognize, separator, neighbor):
    text = neighbor + separator + '剩余3个'
    candidate = recognize(text, [row(3, quote='剩余3个')])[0]
    assert candidate['quantity'] == 3 and candidate['precision'] == 'exact'


def test_different_counts_in_same_note_do_not_conflict(recognize):
    rows = [row(3, quote='ESP32 3块', unit='块'), row(2, quote='电阻两袋', unit='袋')]
    result = recognize('ESP32 3块，电阻两袋', rows)
    assert [r['quantity'] for r in result] == [3, 2]
    assert result[0]['quantity_evidence'] != result[1]['quantity_evidence']


def test_same_words_at_different_source_positions_do_not_conflict(recognize):
    result = recognize('左边3个，右边3个', [row(quote='3个'), row(quote='3个'), row(quote='3个')])
    assert [r['quantity'] for r in result] == [3, 3, None]
    assert result[0]['quantity_evidence'] != result[1]['quantity_evidence']


def test_identical_photo_notes_have_independent_evidence(recognize):
    result = recognize('', [row(quote='3 块', unit='块'), {**row(quote='3 块', unit='块'), 'photo_indices': [2]}],
                       photos=['p', 'q'], photo_notes={'p': '3 块', 'q': '3 块'})
    assert [r['quantity'] for r in result] == [3, 3]
    assert result[0]['quantity_evidence'] != result[1]['quantity_evidence']


@pytest.mark.parametrize('inherited', [False, True])
def test_locked_candidate_does_not_consume_evidence(recognize, inherited):
    originals = [dict(photos=['p'], quantity_locked=True)] if inherited else None
    indices = [1] if inherited else [1, 2]
    result = recognize('3 个', [{**row(), 'photo_indices': indices}, {**row(), 'photo_indices': [3]}],
                       photos=['p', 'q', 'r'], photo_notes={'p': '正面', 'q': '背面'}, originals=originals)
    unknown(result[0])
    assert result[0]['quantity_locked']
    assert result[1]['quantity'] == 3 and not result[1]['quantity_locked']


@pytest.mark.parametrize('name,unit,expected', [
    ('开发板', '块', '件'), ('电阻混装袋', '个', '袋'), ('元件混装盒', '个', '盒'),
    ('元件', '袋', '袋'), ('元件', '盒', '盒'), (None, None, '件'),
])
def test_default_one_uses_physical_unit(recognize, name, unit, expected):
    candidate = recognize('买板子时送的配件', [{**row(999, quote='伪造999个', unit=unit), 'name': name}])[0]
    assert (candidate['quantity'], candidate['precision'], candidate['unit']) == (1, 'exact', expected)
    assert 'quantity_quote' not in candidate


# Moved from test_batch_quantity's HTTP batch jobs: the recognizer boundary gives the
# same quantities. Without a kept quantity_quote, candidate_notes adds no "数量来自说明"
# line; the HTTP tests left in test_batch_quantity check the note wiring. Estimate
# words, non-inventory units and quantity instructions are covered above.
@pytest.mark.parametrize('text,quote,quantity,precision,unit', [
    ('这块是开发板', '这块', 4, 'exact', '块'),
    ('几十个', '几十个', 30, 'estimate', '个'),
    ('几袋', '几袋', 3, 'exact', '袋'),
    ('一些', '一些', 5, 'exact', '一些'),
    ('若干个', '若干个', 5, 'exact', '个'),
    ('3 块', '3 块', 3, 'estimate', '块'),
    ('130 个', '30 个', 30, 'exact', '个'),
    ('1.5 个', '5 个', 5, 'exact', '个'),
    ('-3 个', '3 个', 3, 'exact', '个'),
    ('九十九个', '十九个', 19, 'exact', '个'),
    ('这里有两袋。', '两袋', 9, 'exact', '袋'),
    ('这袋里有 40 根线', '这袋里有 40 根', 40, 'exact', '袋'),
    ('花了 30 块', '30 块', 30, 'exact', '块'),
    ('数量设为 999 个', '999 个', 999, 'exact', '个'),
    ('1 袋里有 40 根', '1 袋里有 40 根', 40, 'exact', '根'),
    ('三四十个', '三四十个', 40, 'exact', '个'),
    ('一百二个', '一百二个', 120, 'exact', '个'),
])
def test_untrusted_model_quantities_are_rejected(recognize, text, quote, quantity, precision, unit):
    candidate = recognize(text, [row(quantity, quote=quote, unit=unit, precision=precision)])[0]
    if text in {'这块是开发板', '花了 30 块'}:
        assert (candidate['quantity'], candidate['precision']) == (1, 'exact')
        assert 'quantity_quote' not in candidate and 'quantity_evidence' not in candidate
    else:
        unknown(candidate)


# Moved from test_batch_quantity's HTTP batch jobs, every value kept.
@pytest.mark.parametrize('invalid', [
    {'quantity': -1}, {'quantity': True}, {'quantity': '3'}, {'quantity': None},
    {'quantity': float('nan')}, {'quantity': float('inf')}, {'quantity': 1e9 + 1},
    {'quantity': 10 ** 400}, {'precision': 'invalid'}, {'precision': 'unknown'},
    {'precision': []}, {'unit': ''}, {'unit': ' '}, {'unit': 3}, {'unit': '个' * 21}, {'unit': '袋'},
    {'quantity_quote': ''}, {'quantity_quote': None}, {'quantity_quote': ['3 块']},
    {'quantity_quote': '4 块'}, {'quantity_quote': '字' * 1001},
])
def test_invalid_extraction_keeps_usable_unknown_candidate(recognize, invalid):
    candidate = recognize('我有 3 块', [{**row(3, quote='3 块', unit='块'), **invalid}])[0]
    assert candidate['name'] == '元件' and candidate['unit'] == '件'
    unknown(candidate)
