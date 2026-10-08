import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

import pytest
from werkzeug.exceptions import Conflict

import batches
import categories
import manage
import recognition
from app import create_app

ROOT = Path(__file__).resolve().parents[1]


def test_taxonomy_document_and_prompts_share_source():
    doc = (ROOT / '.agents/skills/inventory-intake-classification/references/taxonomy.md').read_text()
    generated = doc.split('<!-- BEGIN GENERATED TAXONOMY -->\n')[1].split('\n<!-- END GENERATED TAXONOMY -->')[0]
    assert generated == categories.taxonomy_markdown()
    labels = set()
    for group in categories.category_table():
        labels.add(group['name'])
        labels.update(group['name'] + '/' + child for child in group['children'])
    assert all(not target or target in labels for target in categories.TAXONOMY['legacy_mappings'].values())
    for prompt in [recognition.PROMPT, batches.PROMPT]:
        assert len(prompt) <= 600
        assert categories.prompt_categories() in prompt
        for group in categories.category_table():
            assert group['name'] in prompt
            assert all(child in prompt for child in group['children'])


@pytest.mark.parametrize('name,model,old,target,confirm', [
    ('电脑', '', '电脑', '电脑与配件/电脑', False),
    ('开发板', '', '教育用机械电子套件', '开发板与模块/套件', False),
    ('耳机', '', '数码', '数码设备/音频', True),
    ('设备', 'iPad Pro', '数码产品', '数码设备/手机与平板', True),
    ('衣服', '长袖/L', '衣物', '衣物/上装', True),
    ('泳裤', '', '衣物', '衣物/运动服', True),
    ('卫衣套装', '上衣+卫裤', '衣物', '衣物', True),
    ('布鞋', '鞋子', '衣物', '衣物', True),
    ('头显', 'Vision Pro', '数码', '数码设备', True),
    ('强力胶', '', '工具', '工具', True),
    ('收纳包', '', '箱包', '箱包', False),
    ('徽章', '', '玩具', '玩具与收藏', False),
    ('书架', '', '家居', '日用与家居/家居装饰', False),
    ('电阻混装袋', '', '', '电子元器件/被动元件', True),
    ('物品', '', '', '其他', True),
    ('物品', '', '历史自定义', '历史自定义', True),
    ('物品', '', '电子元器件/被动元件', '电子元器件/被动元件', False),
])
def test_conservative_suggestions(name, model, old, target, confirm):
    value, basis, needs_confirmation = categories.suggest_category(name, model, old)
    assert (value, needs_confirmation) == (target, confirm)
    assert basis
    if confirm:
        assert '需确认' in basis


@pytest.fixture
def inventory(tmp_path):
    data = tmp_path / 'data'
    app = create_app(data, password='test', testing=True)
    notes = tmp_path / 'notes'
    notes.mkdir()
    for name, category in [('电脑', '电脑'), ('iPad', '数码产品'), ('未知', ''), ('背包', '箱包')]:
        (notes / (name + '.md')).write_text(f'---\n类别: {category}\n---\n原始正文')
    manage.import_notes(app, notes, apply=True)
    # Maintenance must leave in-progress jobs untouched; app startup would reset it.
    with app.app_context(), app.db() as conn:
        item_id = conn.execute('SELECT id FROM items LIMIT 1').fetchone()[0]
        conn.execute('INSERT INTO recognition_jobs VALUES(?,?,?,?,?,?,?,?,?,?)',
                     (str(uuid.uuid4()), item_id, 1, '[]', 'running', None, None, 'test', '', ''))
    return data


def database_dump(data):
    with sqlite3.connect(data / 'inventory.sqlite3') as conn:
        return '\n'.join(conn.iterdump())


def test_preview_cli_read_only_and_no_initialization(inventory, tmp_path):
    before = database_dump(inventory)
    # SQLite can create WAL/SHM bookkeeping even for mode=ro readers.
    def files():
        return sorted(p.relative_to(inventory) for p in inventory.rglob('*')
                      if p.name not in ('inventory.sqlite3-wal', 'inventory.sqlite3-shm'))
    before_files = files()
    result = subprocess.run([sys.executable, str(ROOT / 'manage.py'), 'normalize-categories',
                             '--data', str(inventory)], check=True, capture_output=True, text=True)
    preview = json.loads(result.stdout)
    assert (preview['total'], preview['changed'], preview['needs_confirmation'], preview['applied']) == (4, 3, 2, 0)
    assert database_dump(inventory) == before
    assert files() == before_files
    missing = tmp_path / 'missing'
    with pytest.raises(sqlite3.OperationalError):
        manage.normalize_categories(missing)
    assert not missing.exists()


def test_apply_history_version_and_skip_unconfirmed(inventory):
    with sqlite3.connect(inventory / 'inventory.sqlite3') as conn:
        conn.row_factory = sqlite3.Row
        before = {r['id']: dict(r) for r in conn.execute('SELECT * FROM items')}
    result = manage.normalize_categories(inventory, apply=True)
    assert result['applied'] == 1
    with sqlite3.connect(inventory / 'inventory.sqlite3') as conn:
        conn.row_factory = sqlite3.Row
        after = {r['id']: dict(r) for r in conn.execute('SELECT * FROM items')}
        history = [dict(r) for r in conn.execute('SELECT * FROM history')]
        assert len(history) == 1
        entry = history[0]
        assert entry['reason'] == '分类归一；原分类："电脑"'
        assert json.loads(entry['before_json'])['category'] == '电脑'
        assert json.loads(entry['after_json'])['category'] == '电脑与配件/电脑'
        assert conn.execute('SELECT kind FROM operations').fetchone()[0] == 'edit'
        assert conn.execute('SELECT status FROM recognition_jobs').fetchone()[0] == 'running'
    for item_id, original in before.items():
        if original['category'] == '电脑':
            assert after[item_id]['version'] == original['version'] + 1
            assert after[item_id]['category'] == '电脑与配件/电脑'
            for field in original.keys() - {'version', 'updated_at', 'category'}:
                assert after[item_id][field] == original[field]
        else:
            assert after[item_id] == original
    assert manage.normalize_categories(inventory, apply=True)['applied'] == 0


def test_apply_keeps_concurrent_edit(inventory, monkeypatch):
    original_transaction = manage.transaction_item

    def concurrent_edit(conn, payload, fields, editing):
        with conn:
            conn.execute("UPDATE items SET category='人工分类',version=version+1 WHERE id=?", (payload['id'],))
        return original_transaction(conn, payload, fields, editing)

    monkeypatch.setattr(manage, 'transaction_item', concurrent_edit)
    with pytest.raises(Conflict):
        manage.normalize_categories(inventory, apply=True)
    with sqlite3.connect(inventory / 'inventory.sqlite3') as conn:
        assert conn.execute("SELECT category,version FROM items WHERE name='电脑'").fetchone() == ('人工分类', 2)
        assert conn.execute('SELECT COUNT(*) FROM history').fetchone()[0] == 0


def test_apply_rolls_back_when_history_fails(inventory):
    with sqlite3.connect(inventory / 'inventory.sqlite3') as conn:
        conn.execute("CREATE TRIGGER fail_history BEFORE INSERT ON history BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    before = database_dump(inventory)
    with pytest.raises(sqlite3.IntegrityError):
        manage.normalize_categories(inventory, apply=True)
    assert database_dump(inventory) == before


def test_prompt_output_contracts_without_live_model(monkeypatch):
    single = dict(name='模块', category='开发板与模块/功能模块', model='', evidence='丝印', uses='推测用途', uncertainty='补拍背面', confidence='medium')
    monkeypatch.setattr(recognition, 'vision_json', lambda *args: single)
    assert recognition.recognize([]) == single
    single['category'] = '长' * 81
    with pytest.raises(ValueError):
        recognition.recognize([])
    batch = dict(items=[dict(name='模块', model='', category='开发板与模块/功能模块', notes='补拍', photo_indices=[1, 2])])
    monkeypatch.setattr(batches, 'vision_json', lambda *args: batch)
    assert batches.recognize_groups(['front', 'back']) == batch['items']
    batch['items'][0]['category'] = '长' * 81
    with pytest.raises(ValueError):
        batches.recognize_groups(['front', 'back'])


@pytest.mark.parametrize('name,model,label,target', [
    ('物品', '', '电脑', '电脑与配件/电脑'),
    ('设备', 'iPad Pro', '数码产品', '数码设备/手机与平板'),
    ('电阻', '', '未收录的标签', '电子元器件/被动元件'),
    ('设备', '', '数码设备/头显', '数码设备'),
    ('设备', '', '无法识别', '其他'),
    ('设备', '', '', '其他'),
    ('物品', '', ' 电子元器件/连接器 ', '电子元器件/连接器'),
    ('套件', '', '开发板与模块:套件', '开发板与模块/套件'),
    ('物品', '', '电子元器件/机电元件', '电子元器件/机电元件'),
    ('物品', '', '电子元器件/连接器', '电子元器件/连接器'),
    ('物品', '', '配饰', '配饰'),
])
def test_unknown_model_categories_are_normalized_not_rejected(monkeypatch, name, model, label, target):
    single = dict(name=name, model=model, category=label, evidence='证据', uses='用途',
                  uncertainty='请补拍背面', confidence='low')
    batch = dict(items=[dict(name=name, model=model, category=label, notes='请补拍背面', photo_indices=[1])])
    monkeypatch.setattr(recognition, 'vision_json', lambda *args: single)
    monkeypatch.setattr(batches, 'vision_json', lambda *args: batch)
    for result, field in [(recognition.recognize([]), 'uncertainty'),
                          (batches.recognize_groups(['photo'])[0], 'notes')]:
        assert result['category'] == target
        assert '请补拍背面' in result[field]
        if label != target:
            assert json.dumps(label, ensure_ascii=False) in result[field]
            assert '需确认' in result[field]
        else:
            assert result[field] == '请补拍背面'
    assert single['category'] == batch['items'][0]['category'] == label


def test_model_category_audit_respects_existing_note_limits(monkeypatch):
    single = dict(name='物品', model='', category='未收录', evidence='', uses='',
                  uncertainty='字' * 1500, confidence='low')
    batch = dict(items=[dict(name='物品', model='', category='未收录', notes='字' * 1000, photo_indices=[1])])
    monkeypatch.setattr(recognition, 'vision_json', lambda *args: single)
    monkeypatch.setattr(batches, 'vision_json', lambda *args: batch)
    for result, field, limit in [(recognition.recognize([]), 'uncertainty', 1500),
                                 (batches.recognize_groups(['photo'])[0], 'notes', 1000)]:
        assert result['category'] == '其他'
        assert result[field].startswith('模型原分类："未收录"')
        assert '需确认' in result[field]
        assert len(result[field]) == limit
