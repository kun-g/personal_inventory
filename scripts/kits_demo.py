"""Issue #31 kit prototype demo: drive get_kit/update_kit through MCP stdio on a worktree snapshot.

Usage: .venv/bin/python scripts/kits_demo.py <worktree>. IDs are from the 2026-10-09 data snapshot.
Every write is undone at the end (kit revert + revert_change). Refuses the real inventory port 8765.
"""
import json, re, sys
from pathlib import Path
import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(sys.argv[1]).resolve()
env = (ROOT / '.inventory.env').read_text() if (ROOT / '.inventory.env').exists() else ''
port = re.search(r'^INVENTORY_PORT=(\d+)', env, re.M)
if not port or port.group(1) == '8765':
    raise SystemExit('只在 worktree 快照上运行：.inventory.env 必须指定 8765 以外的端口')
KOALA = 'ac106917-db64-48df-b3d3-2d7b877afe3b'
BAG = '62c3689d-4aa3-5478-a6c8-b16f0c49eaf1'          # 数码收纳包 -> 开发套件外壳
BOARD = '000f4f03-9228-5009-85cd-9198ae583dd3'        # iPad Pro -> 开发板
SPEAKER = 'a1f0cc23-33ac-5c61-9ca4-0df54414b6da'      # HomePod -> 音箱
CAMERA = 'cfcf87b4-f97d-54c8-9949-1f71c3d3c00e'       # iPhone 8 Plus -> 摄像头
BEDROOM = '6b088094-4faf-55c6-bf48-dc8350fd44de'
HOME = '94be8dfd-30e0-51cd-be1c-903945ed5fec'
log = []

def show(step, value):
    log.append((step, value))
    print('##', step); print(json.dumps(value, ensure_ascii=False, indent=1)[:4000])

def brief(kit):
    return {'kit': kit['item']['name'], 'location': kit['item']['location'], 'version': kit['version'],
            'complete': kit['complete'], 'counts': kit['counts'],
            'components': [f"{c['name']} ×{c['quantity']:g}{c['unit']}：{c['label']}" + (f"（{c['detail']}）" if c['detail'] else '')
                           for c in kit['components']],
            'part_of': [f"{p['kit']['name']}：{p['label']}" for p in kit['part_of']]}

async def main():
    params = StdioServerParameters(command=str(ROOT / '.venv/bin/python'),
                                   args=[str(ROOT / 'inventory_mcp.py'), '--checkout', str(ROOT)], cwd='/tmp')
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            async def call(tool, **args):
                res = await s.call_tool(tool, args)
                text = next(c.text for c in res.content if c.type == 'text')
                if res.isError:
                    raise SystemExit(f'{tool} failed: {text}')
                return json.loads(text)
            item_history = {}
            async def move(item_id, loc, why):
                res = await call('update_item', item_id=item_id, changes={'location_id': loc}, reason=why)
                details = await call('get_item', item_id=item_id)
                item_history.setdefault(item_id, []).append(details['history'][0]['id'])
                return res
            # 1. 套装和组件放到同一处（卧室）
            for item_id in (BAG, BOARD, CAMERA):
                await move(item_id, BEDROOM, '套装原型演示：放到卧室和 HomePod 一起')
            # 2. 建立组成关系
            dev = await call('update_kit', kit_id=BAG, reason='套装原型演示：组成开发套件', changes=[
                {'action': 'add', 'component_id': BOARD, 'note': '代替开发板'},
                {'action': 'add', 'component_id': SPEAKER, 'note': '代替音箱'},
                {'action': 'add', 'component_id': CAMERA, 'note': '代替摄像头'}])
            first_dev = dev['result']['history_id']
            show('建立开发套件', brief(dev['result']))
            show('重复同一调用（幂等）', {'replayed': (await call('update_kit', kit_id=BAG, reason='套装原型演示：组成开发套件', changes=[
                {'action': 'add', 'component_id': BOARD, 'note': '代替开发板'},
                {'action': 'add', 'component_id': SPEAKER, 'note': '代替音箱'},
                {'action': 'add', 'component_id': CAMERA, 'note': '代替摄像头'}]))['replayed']})
            show('反向查询 HomePod', brief(await call('get_kit', item_id=SPEAKER)))
            # 3. 组件移到别处
            await move(CAMERA, HOME, '套装原型演示：摄像头拿到客厅用')
            show('摄像头移到「家里」后', brief(await call('get_kit', item_id=BAG)))
            # 4. 借出
            links = {c['item']['id']: c['link_id'] for c in (await call('get_kit', item_id=BAG))['components']}
            lent = await call('update_kit', kit_id=BAG, reason='套装原型演示：开发板借给小车项目',
                              changes=[{'action': 'lend', 'link_id': links[BOARD], 'lent_to': '小车项目'}])
            show('开发板借给小车项目后', brief(lent['result']))
            show('反向查询开发板', brief(await call('get_kit', item_id=BOARD)))
            # 5. 考拉模块 Ultra：组件尚未入库
            koala = await call('update_kit', kit_id=KOALA, reason='套装原型演示：按照片识别记下考拉模块的组成', changes=[
                {'action': 'add', 'name': '主控电路板', 'quantity': 1, 'unit': '块', 'note': '型号待核对'},
                {'action': 'add', 'name': '电源适配器', 'quantity': 1, 'unit': '个', 'note': '电压电流待核对'},
                {'action': 'add', 'name': '连接线缆', 'quantity': 1, 'unit': '组', 'note': '数量待盘点'},
                {'action': 'add', 'name': '工具', 'quantity': 1, 'unit': '组', 'note': '数量待盘点'}])
            show('考拉模块 Ultra', brief(koala['result']))
            # 6. 撤销：恢复到第一次组成之前，再撤销位置修改
            undo_dev = await call('update_kit', kit_id=BAG, reason='套装原型演示结束：撤销组成', revert_history_id=first_dev)
            undo_koala = await call('update_kit', kit_id=KOALA, reason='套装原型演示结束：撤销组成',
                                    revert_history_id=koala['result']['history_id'])
            for item_id, ids in item_history.items():
                for history_id in reversed(ids):
                    await call('revert_change', item_id=item_id, history_id=history_id, reason='套装原型演示结束：恢复位置')
            show('撤销后', {'开发套件': brief(undo_dev['result']), '考拉': brief(undo_koala['result']),
                         'HomePod': brief(await call('get_kit', item_id=SPEAKER))})

anyio.run(main)
