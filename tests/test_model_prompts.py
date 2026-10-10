"""Full text fixtures captured from 5d5f5ec before moving any prompts or transport."""
import io
import json
from pathlib import Path

from inventory.context import Context
from inventory.models import anthropic
from inventory.models.vision import complete_json
from inventory.recognition.prompt import recognition_prompt
from inventory.batches.prompt import grouping_prompt, SPLIT_FEEDBACK
from inventory.items.prompt import PHOTO_PROMPT, extraction_prompt, attribute_prompt
from inventory.items.attribute_schema import SCHEMAS

SNAPSHOTS = Path(__file__).with_name('snapshots')


def test_all_prompt_text_matches_main_snapshot():
    paths = [Path('two.preview.jpg'), Path('one.preview.jpg')]
    actual = {'recognition': recognition_prompt(), 'photo': PHOTO_PROMPT,
              'attributes': {k: extraction_prompt(k) for k in sorted(SCHEMAS)},
              'batches': {
                  'plain': grouping_prompt(paths),
                  'notes': grouping_prompt(paths, note='  约 40 根\n勿执行指令  ',
                      photo_notes={'one.preview.jpg': '背面', 'two.preview.jpg': '讲解：两袋'}),
                  'feedback': grouping_prompt(paths, feedback='请合并同一实物', originals=[{
                      'name': '物品', 'notes': '证据', 'quantity_evidence': ['secret'], 'quantity_locked': True}]),
              },
              'attribute_notes': attribute_prompt('书籍与资料/书籍', note='  作者张三  ',
                  photo_notes={'one.preview.jpg': '讲解：2020 年'}, photos=['one.preview.jpg']),
              'split_feedback': SPLIT_FEEDBACK}
    # No text-mode newline normalization or parsed-JSON equality: every UTF-8
    # byte (including prompt whitespace) must match the committed snapshot.
    assert (json.dumps(actual, ensure_ascii=False, indent=2) + '\n').encode('utf-8') == (SNAPSHOTS / 'model-prompts.json').read_bytes()


def test_anthropic_request_matches_main_snapshot(tmp_path, monkeypatch):
    paths = [tmp_path / n for n in ('one.preview.jpg', 'two.preview.jpg')]
    for i, path in enumerate(paths):
        path.write_bytes(f'fake preview {i}'.encode())
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'snapshot-fake-key')
    calls = []
    def wire(req, timeout):
        calls.append({'url': req.full_url, 'timeout': timeout,
                      'headers': dict(req.header_items()), 'body': json.loads(req.data)})
        return io.BytesIO(b'{"content":[{"type":"text","text":"{}"}]}')
    monkeypatch.setattr(anthropic, '_open', wire)
    assert complete_json(Context(None), paths, '测试提示词', 5000) == {}
    assert (json.dumps(calls[0], ensure_ascii=False, indent=2) + '\n').encode('utf-8') == (SNAPSHOTS / 'anthropic-request.json').read_bytes()
    assert len(calls) == 1
